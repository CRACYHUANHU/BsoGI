"""配置档案（配置方案）：把 configs 下的关键文件快照成一套命名方案，可切换/导出/导入。

档案目录：``configs/profiles/<name>/``，内含 ``meta.json`` 和 ``files/``，
``files/`` 里按原相对路径保存（app.yaml、onedragon.yaml、schedules.yaml、
triggers.yaml、tasks/*.yaml、flows/*.yaml ...）。

切换档案：先把当前配置备份到 ``configs/profiles/.backup-<时间>/``，
再把档案文件覆盖回 configs（tasks/flows 下多余的 yaml 会移除，保证一致）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from typing import Any, Optional

import yaml

from .paths import CONFIG_DIR

#: 根目录下参与快照的配置文件（存在才复制）
ROOT_FILES = ("app.yaml", "onedragon.yaml", "schedules.yaml", "triggers.yaml",
              "actions.yaml", "servers.yaml", "commands.yaml")
#: 参与快照的子目录（只收 *.yaml / *.yml）
SUB_DIRS = ("tasks", "flows")
#: 允许从 zip 导入的相对路径形态
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff]{0,39}$")
_SAFE_REL = re.compile(r"^(?:[A-Za-z0-9_\-]+/)*(?:[A-Za-z0-9_\-]+\.ya?ml)$")


class ProfileError(ValueError):
    """档案操作失败（名称非法、档案不存在、zip 内容非法等）。"""


@dataclass
class Profile:
    name: str
    path: str
    files: list[str] = field(default_factory=list)
    updated_at: float = 0.0

    def summary(self) -> str:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.updated_at)) if self.updated_at else "—"
        return f"{self.name} · {len(self.files)} 个文件 · 更新 {when}"


def validate_profile_name(name: str) -> str:
    name = str(name or "").strip()
    if not name or not _SAFE_NAME.match(name) or name.startswith("."):
        raise ProfileError("方案名只能用中文、字母、数字、_ 和 -，长度 1–40")
    return name


class ProfileStore:
    def __init__(self, config_dir: Optional[str] = None):
        self.config_dir = os.path.abspath(config_dir or CONFIG_DIR)
        self.profiles_dir = os.path.join(self.config_dir, "profiles")
        self._active_path = os.path.join(self.profiles_dir, "active.txt")

    # ── 基础 ────────────────────────────────────────────────────────────
    def profile_dir(self, name: str) -> str:
        return os.path.join(self.profiles_dir, validate_profile_name(name))

    def exists(self, name: str) -> bool:
        try:
            return os.path.isdir(self.profile_dir(name))
        except ProfileError:
            return False

    def _files_root(self, name: str) -> str:
        return os.path.join(self.profile_dir(name), "files")

    def _collect_current(self) -> list[tuple[str, str]]:
        """收集当前 configs 里要进快照的文件：[(相对路径, 绝对路径)]。"""
        out: list[tuple[str, str]] = []
        for rel in ROOT_FILES:
            src = os.path.join(self.config_dir, rel)
            if os.path.isfile(src):
                out.append((rel, src))
        for sub in SUB_DIRS:
            d = os.path.join(self.config_dir, sub)
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if fn.startswith("_") or fn.startswith("."):
                    continue
                if not fn.lower().endswith((".yaml", ".yml")):
                    continue
                src = os.path.join(d, fn)
                if os.path.isfile(src):
                    out.append((f"{sub}/{fn}", src))
        return out

    def list(self) -> list[Profile]:
        out: list[Profile] = []
        if not os.path.isdir(self.profiles_dir):
            return out
        for name in sorted(os.listdir(self.profiles_dir)):
            if name.startswith("."):
                continue
            d = os.path.join(self.profiles_dir, name)
            if not os.path.isdir(d):
                continue
            files = self._profile_files(name)
            mtime = 0.0
            for rel in files:
                p = os.path.join(d, "files", rel.replace("/", os.sep))
                try:
                    mtime = max(mtime, os.path.getmtime(p))
                except OSError:
                    pass
            out.append(Profile(name=name, path=d, files=files, updated_at=mtime))
        return out

    def _profile_files(self, name: str) -> list[str]:
        root = self._files_root(name)
        out: list[str] = []
        if not os.path.isdir(root):
            return out
        for dirpath, _dirs, fnames in os.walk(root):
            for fn in sorted(fnames):
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if rel.lower().endswith((".yaml", ".yml")):
                    out.append(rel)
        return sorted(out)

    def current(self) -> str:
        try:
            with open(self._active_path, "r", encoding="utf-8") as f:
                name = f.read().strip()
            return name if name and self.exists(name) else ""
        except OSError:
            return ""

    # ── 保存 / 切换 / 删除 ──────────────────────────────────────────────
    def save_current(self, name: str) -> Profile:
        """把当前 configs 快照保存为命名方案（同名覆盖）。"""
        name = validate_profile_name(name)
        pdir = self.profile_dir(name)
        files_root = self._files_root(name)
        os.makedirs(pdir, exist_ok=True)
        tmp = files_root + ".tmp"
        if os.path.isdir(tmp):
            shutil.rmtree(tmp)
        os.makedirs(tmp)
        files: list[str] = []
        for rel, src in self._collect_current():
            dst = os.path.join(tmp, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            files.append(rel)
        if os.path.isdir(files_root):
            shutil.rmtree(files_root)
        os.replace(tmp, files_root)
        meta = {"name": name, "updated_at": time.time(), "files": files}
        with open(os.path.join(pdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return Profile(name=name, path=pdir, files=files, updated_at=meta["updated_at"])

    def activate(self, name: str) -> str:
        """切换到指定方案；先备份当前配置到 .backup-<时间>，返回备份目录。"""
        name = validate_profile_name(name)
        if not self.exists(name):
            raise ProfileError(f"配置方案不存在：{name}")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = os.path.join(self.profiles_dir, f".backup-{stamp}")
        n = 1
        while os.path.exists(backup):
            backup = os.path.join(self.profiles_dir, f".backup-{stamp}-{n}")
            n += 1
        files_root = self._files_root(name)
        src_files = self._profile_files(name)
        if not src_files:
            raise ProfileError(f"配置方案是空的：{name}")
        # 1) 备份当前
        os.makedirs(backup, exist_ok=True)
        for rel, src in self._collect_current():
            dst = os.path.join(backup, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        # 2) 覆盖
        os.makedirs(self.config_dir, exist_ok=True)
        for sub in SUB_DIRS:
            d = os.path.join(self.config_dir, sub)
            if not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if fn.startswith("_") or fn.startswith("."):
                    continue
                if fn.lower().endswith((".yaml", ".yml")):
                    try:
                        os.remove(os.path.join(d, fn))
                    except OSError:
                        pass
        for rel in src_files:
            src = os.path.join(files_root, rel.replace("/", os.sep))
            dst = os.path.join(self.config_dir, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        os.makedirs(self.profiles_dir, exist_ok=True)
        with open(self._active_path, "w", encoding="utf-8") as f:
            f.write(name)
        return backup

    def delete(self, name: str) -> bool:
        name = validate_profile_name(name)
        if not self.exists(name):
            return False
        shutil.rmtree(self.profile_dir(name))
        if self.current() == name:
            try:
                os.remove(self._active_path)
            except OSError:
                pass
        return True

    # ── 导出 / 导入 ─────────────────────────────────────────────────────
    def export_profile(self, name: str, out_path: str) -> str:
        """把方案打成 zip（含 meta.json + files/...）。"""
        name = validate_profile_name(name)
        if not self.exists(name):
            raise ProfileError(f"配置方案不存在：{name}")
        files = self._profile_files(name)
        if not files:
            raise ProfileError(f"配置方案是空的：{name}")
        os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
        root = self._files_root(name)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel in files:
                zf.write(os.path.join(root, rel.replace("/", os.sep)), "files/" + rel)
            meta = os.path.join(self.profile_dir(name), "meta.json")
            if os.path.isfile(meta):
                zf.write(meta, "meta.json")
        return out_path

    def import_profile(self, zip_path: str, name: Optional[str] = None) -> Profile:
        """从 zip 导入为方案（非法内容拒绝且不改动任何现有文件）。"""
        if not os.path.isfile(zip_path):
            raise ProfileError(f"找不到文件：{zip_path}")
        try:
            zf = zipfile.ZipFile(zip_path, "r")
        except zipfile.BadZipFile as e:
            raise ProfileError(f"不是有效的 zip 文件：{e}") from e
        with zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            parsed: dict[str, bytes] = {}
            for n in names:
                rel = n.replace("\\", "/")
                if rel == "meta.json":
                    continue
                if rel.startswith("files/"):
                    rel = rel[len("files/"):]
                if ".." in rel.split("/") or rel.startswith("/") or not _SAFE_REL.match(rel):
                    raise ProfileError(f"zip 内含非法路径：{n}")
                data = zf.read(n)
                if rel.lower().endswith((".yaml", ".yml")):
                    try:
                        yaml.safe_load(data.decode("utf-8"))
                    except Exception as e:  # noqa: BLE001
                        raise ProfileError(f"YAML 解析失败（{rel}）：{e}") from e
                parsed[rel] = data
        if not parsed:
            raise ProfileError("zip 里没有可导入的配置文件（需要 files/app.yaml 等）")
        if not name:
            base = os.path.splitext(os.path.basename(zip_path))[0]
            name = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", base) or "imported"
        name = validate_profile_name(name)
        pdir = self.profile_dir(name)
        files_root = self._files_root(name)
        tmp = files_root + ".tmp"
        if os.path.isdir(tmp):
            shutil.rmtree(tmp)
        os.makedirs(tmp)
        for rel, data in parsed.items():
            dst = os.path.join(tmp, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(data)
        os.makedirs(pdir, exist_ok=True)
        if os.path.isdir(files_root):
            shutil.rmtree(files_root)
        os.replace(tmp, files_root)
        files = self._profile_files(name)
        meta = {"name": name, "updated_at": time.time(), "files": files, "imported_from": os.path.basename(zip_path)}
        with open(os.path.join(pdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return Profile(name=name, path=pdir, files=files, updated_at=meta["updated_at"])


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="BsoGI 配置方案（配置档案）")
    ap.add_argument("--config-dir", default=None)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    p = sub.add_parser("save"); p.add_argument("name")
    p = sub.add_parser("use"); p.add_argument("name")
    p = sub.add_parser("delete"); p.add_argument("name")
    p = sub.add_parser("export"); p.add_argument("name"); p.add_argument("out")
    p = sub.add_parser("import"); p.add_argument("zip"); p.add_argument("--name", default=None)
    args = ap.parse_args(argv)
    store = ProfileStore(args.config_dir)
    try:
        if args.cmd == "list":
            cur = store.current()
            for pr in store.list():
                print(("* " if pr.name == cur else "  ") + pr.summary())
        elif args.cmd == "save":
            pr = store.save_current(args.name); print("已保存方案：", pr.summary())
        elif args.cmd == "use":
            b = store.activate(args.name); print(f"已切换方案：{args.name}（原配置备份在 {b}）")
        elif args.cmd == "delete":
            print("已删除" if store.delete(args.name) else "方案不存在")
        elif args.cmd == "export":
            print("已导出：", store.export_profile(args.name, args.out))
        elif args.cmd == "import":
            pr = store.import_profile(args.zip, args.name); print("已导入：", pr.summary())
        else:
            ap.print_help()
        return 0
    except ProfileError as e:
        print("错误：" + str(e))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
