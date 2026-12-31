#!/usr/bin/env python3
"""把 fnpack 产出的 .fpk 归档内文件 owner 规范化为 root:root，并修正 mode。

为什么需要：
  fnOS 解包后以 root 执行 cmd/*；tar 内 uid 非 0 的文件会被剥掉执行位，应用起不来。
  Linux 开发机靠 `unshare -r --map-root-user fnpack build …` 让归档内 uid=0；
  macOS 没有 unshare，fnpack 会原样写入本机 uid（如 501）和 umask 权限（常为 0700）。

做什么（只处理 --nosign 包，签名包改归档会破坏签名）：
  1. 外层 .fpk（gzip tar）：所有条目 uid/gid → 0，uname/gname → root；
     目录 0755，脚本/可执行文件 0755，其余文件 0644。
  2. 内层 app.tgz（同样是 gzip tar，fnOS 解到 /vol1/@appcenter/<app>/app/）：同样规范化。

用法：
  scripts/fix-fpk-uid.py <in.fpk> <out.fpk>
"""
import io
import os
import sys
import tarfile

# cmd/ 下的生命周期脚本（fnOS 以 root 直接执行）
CMD_NAMES = {"main", "install_init", "install_callback", "upgrade_init", "upgrade_callback",
             "uninstall_init", "uninstall_callback", "config_init", "config_callback"}
# app/ 下带 shebang、由 cmd/main 直接以 python 启动的脚本
APP_EXEC_NAMES = {"server.py", "nas_pick.py"}


def _norm(ti: tarfile.TarInfo) -> None:
    """uid/gid → root，mode 按类型规范化（原地修改）。"""
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    name = os.path.basename(ti.name.rstrip("/"))
    parent = ti.name.rstrip("/").split("/")
    in_cmd = len(parent) >= 2 and parent[-2] == "cmd"
    if ti.isdir():
        ti.mode = 0o755
    elif in_cmd or name in CMD_NAMES or name in APP_EXEC_NAMES:
        ti.mode = 0o755
    else:
        ti.mode = 0o644


def _rewrite_gz_tar(data: bytes, nested_app_tgz: bool) -> bytes:
    """重写一个 gzip tar 字节串：规范化 owner/mode；nested_app_tgz=True 时递归处理内层 app.tgz。"""
    src = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    members = src.getmembers()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as dst:
        for ti in members:
            if ti.isfile():
                payload = src.extractfile(ti).read()
                if nested_app_tgz and os.path.basename(ti.name) == "app.tgz":
                    payload = _rewrite_gz_tar(payload, nested_app_tgz=False)
                    ti.size = len(payload)
                _norm(ti)
                dst.addfile(ti, io.BytesIO(payload))
            else:
                _norm(ti)
                dst.addfile(ti)
    src.close()
    return out.getvalue()


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src_path, dst_path = sys.argv[1], sys.argv[2]
    with open(src_path, "rb") as fh:
        data = fh.read()
    fixed = _rewrite_gz_tar(data, nested_app_tgz=True)
    with open(dst_path, "wb") as fh:
        fh.write(fixed)
    print(f"[fix-uid] {os.path.basename(dst_path)}: owner→root:root, mode normalized (outer + app.tgz)")


if __name__ == "__main__":
    main()
