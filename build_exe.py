"""
FreePEP 一键打包分发脚本 (build_exe.py)
功能：
1. 安装并检查项目依赖与 PyInstaller
2. 打包 WebUI 为独立可执行文件 FreePEP.exe
3. 自动抓取并内嵌 Chromium 便携版浏览器内核至 dist/FreePEP/browsers/
4. 生成开箱即用的完全独立便携版压缩包 (FreePEP-Windows-x64.zip)
"""

import os
import sys
import shutil
import zipfile
import subprocess

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def prepare_dependencies():
    python = sys.executable
    subprocess.check_call([
        python, "-m", "pip", "install", "--disable-pip-version-check",
        "-r", "requirements.txt", "pyinstaller", "playwright>=1.49",
    ])
    subprocess.check_call([python, "-c", "import webui, PyInstaller"])


def build_package():
    print("=" * 65)
    print("       🚀 FreePEP 独立 EXE 便携发行包打包脚本")
    print("=" * 65)

    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    prepare_dependencies()

    dist_dir = os.path.abspath(os.environ.get("FREEPEP_DIST", "dist"))
    out_app_dir = os.path.join(dist_dir, "FreePEP")
    downloads = os.path.join(out_app_dir, "downloads")
    if os.path.isdir(downloads) and os.listdir(downloads):
        raise RuntimeError("输出目录含 downloads，请指定新的 FREEPEP_DIST 目录以保留下载文件。")

    # 1. 组装 PyInstaller 命令
    print("\n[1/3] 正在使用 PyInstaller 编译 Python 代码与依赖...")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=FreePEP",
        "--distpath", dist_dir,
        "--onedir",                       # 目录模式（比单文件解压更快、更利于内嵌浏览器）
        "--collect-all=playwright",        # 打包 playwright driver 与所有依赖
        "--hidden-import=uvicorn.logging",
        "--hidden-import=uvicorn.loops",
        "--hidden-import=uvicorn.loops.auto",
        "--hidden-import=uvicorn.protocols",
        "--hidden-import=uvicorn.protocols.http",
        "--hidden-import=uvicorn.protocols.http.auto",
        "--hidden-import=uvicorn.protocols.websockets",
        "--hidden-import=uvicorn.protocols.websockets.auto",
        "--hidden-import=uvicorn.lifespan",
        "--hidden-import=uvicorn.lifespan.on",
        "--clean",
        "-y",
        "webui.py"
    ]

    subprocess.check_call(cmd)
    print("[+] 核心程序 FreePEP.exe 编译成功！")

    # WebUI 只使用 headless=True。将对应版本的内核直接安装到发行目录。
    print("\n[2/3] 正在打包绿色便携版 Chromium 浏览器内核...")
    browsers = os.path.join(out_app_dir, "browsers")
    subprocess.check_call(
        [sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"],
        env={**os.environ, "PLAYWRIGHT_BROWSERS_PATH": browsers},
    )

    # 拷贝默认说明和依赖
    for f in ["README.md", "pep_catalog.json"]:
        if os.path.exists(f):
            shutil.copy2(f, os.path.join(out_app_dir, f))

    # 3. 压缩为发布 ZIP 包
    print("\n[3/3] 正在生成发布压缩包...")
    zip_name = "FreePEP-Windows-x64.zip"
    zip_path = os.path.join(dist_dir, zip_name)
    if os.path.exists(zip_path):
        os.remove(zip_path)

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(out_app_dir):
            for file in files:
                abs_f = os.path.join(root, file)
                rel_f = os.path.relpath(abs_f, dist_dir)
                zipf.write(abs_f, rel_f)

    zip_size_mb = round(os.path.getsize(zip_path) / (1024 * 1024), 2)
    print("\n" + "=" * 65)
    print(f"🎉 打包全部完成！")
    print(f"📁 绿色便携文件夹: {out_app_dir}")
    print(f"📦 最终分发压缩包: {zip_path} ({zip_size_mb} MB)")
    print("=" * 65)
    print("\n👉 分发使用说明：")
    print("   直接将 FreePEP-Windows-x64.zip 发送给用户即可。")
    print("   用户解压后双击 FreePEP.exe，无需配置 Python，会自动弹出浏览器打开页面！\n")


if __name__ == "__main__":
    build_package()
