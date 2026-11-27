"""JSON 持久化层（多文件布局）。

存储布局（``--data`` 指向一个目录）::

    <store>/index.json            版本、账户清单（id → 文件名）、预算
    <store>/accounts/<id>.json    账户元数据 + 以该账户为源的交易

转账交易记在转出账户的文件里；转入账户的余额由读取时合并推导。
内存中的 :class:`LedgerData` 仍是全量账本，文件拆分只是持久化细节，
service / report / cli 层不感知。

写入策略：每个文件先写同目录临时文件并 fsync，再 ``os.replace``
原子替换；index 最后写，作为提交点。任何一步失败都不破坏已提交状态。

迁移策略：旧版单文件（``ledger.json``）首次访问时自动迁移——先把新布局
全部写成功，再把旧文件改名为 ``*.legacy`` 保留；迁移中途失败则旧文件
原样不动，绝不静默丢弃数据。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .models import (
    SCHEMA_VERSION,
    Account,
    Budget,
    Transaction,
)


class StorageError(Exception):
    """数据文件读取或解析失败。"""


@dataclass
class LedgerData:
    """账本全部数据。"""

    accounts: List[Account] = field(default_factory=list)
    transactions: List[Transaction] = field(default_factory=list)
    budgets: List[Budget] = field(default_factory=list)

    # ---- 查询辅助 -------------------------------------------------
    def account_by_id(self, account_id: str) -> Optional[Account]:
        for acc in self.accounts:
            if acc.id == account_id:
                return acc
        return None

    def account_by_name(self, name: str) -> Optional[Account]:
        for acc in self.accounts:
            if acc.name == name:
                return acc
        return None

    def budget_by_category(self, category: str) -> Optional[Budget]:
        for b in self.budgets:
            if b.category == category:
                return b
        return None


def default_data_path() -> Path:
    """默认数据目录：``~/.ledger-cli/ledger``。"""
    return Path.home() / ".ledger-cli" / "ledger"


# ---- 校验辅助 -------------------------------------------------------
_FILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+\.json$")


def _fail(path: Path, message: str) -> StorageError:
    return StorageError(f"{path}: {message}")


def _parse_json(text: str, path: Path) -> object:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise _fail(path, f"已损坏（JSON 解析失败，第 {exc.lineno} 行）: {exc.msg}")


def _require_dict(raw: object, path: Path) -> dict:
    if not isinstance(raw, dict):
        raise _fail(path, "顶层结构必须是 JSON 对象")
    return raw


def _check_version(raw: dict, path: Path) -> None:
    version = raw.get("version")
    if not isinstance(version, int):
        raise _fail(path, f"缺少或非法 version 字段: {version!r}")
    if version > SCHEMA_VERSION:
        raise _fail(
            path,
            f"数据版本 {version} 高于本程序支持的 {SCHEMA_VERSION}，"
            "请升级 ledger-cli",
        )


# ---- 旧版单文件读取（只读，不迁移） ---------------------------------
def _load_legacy_file(path: Path) -> LedgerData:
    """读取旧版单文件账本（v1 结构），仅用于迁移输入。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise _fail(path, f"无法读取: {exc}") from exc
    raw = _require_dict(_parse_json(text, path), path)
    _check_version(raw, path)
    for key in ("accounts", "transactions", "budgets"):
        if not isinstance(raw.get(key), list):
            raise _fail(path, f"字段 {key!r} 必须是数组")
    try:
        accounts = [Account.from_dict(item) for item in raw["accounts"]]
        transactions = [
            Transaction.from_dict(item) for item in raw["transactions"]
        ]
        budgets = [Budget.from_dict(item) for item in raw["budgets"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise _fail(path, f"内容结构不完整: {exc}") from exc
    return LedgerData(
        accounts=accounts,
        transactions=transactions,
        budgets=budgets,
    )


# ---- 新布局读取 -----------------------------------------------------
def _load_index(store: Path) -> dict:
    index_path = store / "index.json"
    if not index_path.is_file():
        raise FileNotFoundError(f"索引文件不存在: {index_path}")
    raw = _require_dict(_parse_json(index_path.read_text(encoding="utf-8"), index_path), index_path)
    _check_version(raw, index_path)
    if not isinstance(raw.get("accounts"), list):
        raise _fail(index_path, "字段 'accounts' 必须是数组")
    if not isinstance(raw.get("budgets"), list):
        raise _fail(index_path, "字段 'budgets' 必须是数组")
    return raw


def _load_account_file(store: Path, entry: dict) -> tuple[Account, list[Transaction]]:
    index_path = store / "index.json"
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        raise _fail(index_path, "账户清单条目必须是含字符串 id 的对象")
    file_name = entry.get("file")
    if not isinstance(file_name, str) or not _FILE_NAME_RE.match(file_name):
        raise _fail(
            index_path,
            f"账户 {entry.get('id')!r} 的文件名非法: {file_name!r}",
        )
    path = store / "accounts" / file_name
    if not path.is_file():
        raise FileNotFoundError(f"账户文件不存在: {path}")
    raw = _require_dict(_parse_json(path.read_text(encoding="utf-8"), path), path)
    _check_version(raw, path)
    account_raw = raw.get("account")
    txs_raw = raw.get("transactions")
    if not isinstance(account_raw, dict):
        raise _fail(path, "缺少 'account' 对象")
    if not isinstance(txs_raw, list):
        raise _fail(path, "字段 'transactions' 必须是数组")
    try:
        account = Account.from_dict(account_raw)
        txs = [Transaction.from_dict(item) for item in txs_raw]
    except (KeyError, TypeError, ValueError) as exc:
        raise _fail(path, f"内容结构不完整: {exc}") from exc
    if account.id != entry["id"]:
        raise _fail(path, f"账户 id 与索引不符: 文件 {account.id} / 索引 {entry['id']}")
    return account, txs


def load(path: Path) -> LedgerData:
    """加载账本。

    ``path`` 为目录时按新布局加载；为文件时按旧版单文件只读加载
    （不触发迁移，迁移由 :func:`canonical_store_path` 负责）。

    Raises:
        FileNotFoundError: 索引或账户文件缺失。
        StorageError: JSON 损坏或结构不合法。
    """
    path = Path(path)
    if path.is_dir():
        raw = _load_index(path)
        accounts: List[Account] = []
        transactions: List[Transaction] = []
        for entry in raw["accounts"]:
            account, txs = _load_account_file(path, entry)
            accounts.append(account)
            transactions.extend(txs)
        # 与 service.record 的排序口径一致，保证跨进程顺序稳定
        transactions.sort(key=lambda t: (t.date, t.id))
        try:
            budgets = [Budget.from_dict(item) for item in raw["budgets"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise _fail(path / "index.json", f"预算结构不完整: {exc}") from exc
        # accounts/ 里出现索引未登记的账户文件视为异常，明确报错而非静默丢弃
        listed = {entry.get("file") for entry in raw["accounts"]}
        try:
            actual = {p.name for p in (path / "accounts").iterdir()}
        except OSError as exc:
            raise _fail(path / "accounts", f"无法枚举: {exc}") from exc
        unknown = actual - listed
        if unknown:
            raise _fail(
                path / "accounts",
                "存在索引未登记的账户文件（可能是上次写入中断），"
                f"未加载: {sorted(unknown)}",
            )
        return LedgerData(
            accounts=accounts,
            transactions=transactions,
            budgets=budgets,
        )
    if path.is_file():
        return _load_legacy_file(path)
    raise FileNotFoundError(f"数据目录不存在: {path}")


# ---- 原子写 ---------------------------------------------------------
_tmp_counter = 0


def _create_temp_file(path: Path) -> "tuple[int, str]":
    """在目标同目录创建独占的临时文件，返回 (fd, 名称)。

    刻意不用 ``tempfile.mkstemp``：它在 Windows 上会把 mode 位映射成
    ACL 操作，某些受限环境（沙箱）会直接拒绝。这里用不带 mode 的
    独占创建，语义等价且不触碰权限位。
    """
    global _tmp_counter
    _tmp_counter += 1
    name = str(path.parent / f".{path.name}.{os.getpid()}.{_tmp_counter}.tmp")
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    return fd, name


def _atomic_write(path: Path, text: str) -> None:
    """先写临时文件并 fsync，再原子替换目标。失败清理临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = _create_temp_file(path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _dump_account_file(account: Account, txs: list[Transaction]) -> str:
    payload = {
        "version": SCHEMA_VERSION,
        "account": account.to_dict(),
        "transactions": [tx.to_dict() for tx in txs],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _dump_index(
    entries: list[dict], budgets: list[Budget]
) -> str:
    payload = {
        "version": SCHEMA_VERSION,
        "accounts": entries,
        "budgets": [b.to_dict() for b in budgets],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def save(data: LedgerData, path: Path) -> None:
    """写入新布局目录：账户文件逐个原子写，index 最后写作为提交点。

    Raises:
        OSError: 写入失败；此前已写入的账户文件会在下次成功保存时被覆盖，
            原提交状态（index）保持不变。
    """
    store = Path(path)
    if store.is_file():
        # 传进来的是旧版单文件：迁移到 sibling 目录后再保存
        store = canonical_store_path(store)
    accounts_dir = store / "accounts"
    accounts_dir.mkdir(parents=True, exist_ok=True)
    # 按账户拆分交易：转账记在转出账户名下
    txs_by_account: dict[str, list[Transaction]] = {}
    for tx in data.transactions:
        txs_by_account.setdefault(tx.account_id, []).append(tx)

    entries: list[dict] = []
    for account in data.accounts:
        file_name = f"{account.id}.json"
        _atomic_write(accounts_dir / file_name, _dump_account_file(account, txs_by_account.get(account.id, [])))
        entries.append({"id": account.id, "file": file_name})
    _atomic_write(store / "index.json", _dump_index(entries, data.budgets))


# ---- 迁移与规范化 ---------------------------------------------------
def canonical_store_path(path: Path) -> Path:
    """返回规范存储目录；旧版单文件首次访问时迁移。

    迁移顺序：完整读取旧文件 → 写全部新文件 → 成功后旧文件改名
    ``*.legacy`` 保留。任何一步失败旧文件原样不动。
    """
    path = Path(path)
    if path.is_dir():
        return path
    if path.is_file():
        return _migrate_legacy_file(path)
    # 不存在：``*.json`` 路径按旧版文件位置理解，规范为 sibling 目录；
    # 其他路径（一般是目录名）原样返回，由 initialize/save 负责创建。
    if path.suffix.lower() == ".json":
        return path.parent / path.stem
    return path


def _migrate_legacy_file(path: Path) -> Path:
    """迁移单个旧版文件到 sibling 目录，成功后旧文件改名 ``*.legacy`` 保留。"""
    if path.suffix.lower() != ".json":
        raise StorageError(f"旧版数据文件必须是 .json: {path}")

    data = _load_legacy_file(path)  # 先完整读通，坏文件不进入迁移
    store = path.parent / path.stem
    if store.exists():
        # 目录已存在（上次迁移中断）：以已提交的目录为准，旧文件保留不动
        return store

    accounts_dir = store / "accounts"
    accounts_dir.mkdir(parents=True, exist_ok=True)
    txs_by_account: dict[str, list[Transaction]] = {}
    for tx in data.transactions:
        txs_by_account.setdefault(tx.account_id, []).append(tx)
    entries: list[dict] = []
    try:
        for account in data.accounts:
            file_name = f"{account.id}.json"
            _atomic_write(
                accounts_dir / file_name,
                _dump_account_file(account, txs_by_account.get(account.id, [])),
            )
            entries.append({"id": account.id, "file": file_name})
        _atomic_write(store / "index.json", _dump_index(entries, data.budgets))
    except BaseException:
        # 清理本次迁移写出的半成品目录，避免留下与旧文件冲突的孤儿
        shutil.rmtree(store, ignore_errors=True)
        raise
    # 全部成功才动旧文件：改名保留，不删除
    legacy = path.with_suffix(".legacy")
    os.replace(path, legacy)
    return store


def initialize(path: Path) -> LedgerData:
    """确保存储目录存在并返回账本；已存在则加载。"""
    store = canonical_store_path(Path(path))
    if store.exists():
        return load(store)
    data = LedgerData()
    save(data, store)
    return data
