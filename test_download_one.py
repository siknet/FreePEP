"""
单本教材下载实测脚本 (test_download_one.py)
默认测试下载死链清单中的《义务教育教科书 语文 一年级下册》(ID: 1211001102241)，
也支持通过 --id 参数指定任意教材 ID。
"""

import os
import sys
import time
import argparse

from pep_core import PepDownloader, is_valid_pdf

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="FreePEP 单本教材下载实测脚本")
    parser.add_argument("--id", default="1211001102241", help="教材 ID (默认: 1211001102241 语文一年级下册)")
    parser.add_argument("--title", default="义务教育教科书 语文 一年级下册", help="教材名称")
    parser.add_argument("--hd", action="store_true", help="是否开启高清大图模式 (large)")
    parser.add_argument("--force", action="store_true", help="即使本地已有 PDF 也强制重新下载")
    args = parser.parse_args()

    def log_cb(msg: str):
        print(msg, flush=True)

    start = time.time()
    print(f"[*] 开始实测下载: 《{args.title}》 (ID: {args.id})", flush=True)

    with PepDownloader(headless=True) as dl:
        pdf_path = dl.download_book(
            book_id=args.id,
            custom_title=args.title,
            sub_dir="test_recheck",
            log_cb=log_cb,
            skip_if_exists=not args.force,
            clean_temp=True,
            quiet=False,
            high_res=args.hd,
        )

    elapsed = round(time.time() - start, 1)
    if pdf_path and is_valid_pdf(pdf_path):
        size_mb = round(os.path.getsize(pdf_path) / (1024 * 1024), 2)
        print(f"\n[✔] 实测成功！耗时 {elapsed}s，文件大小 {size_mb} MB", flush=True)
        print(f"    保存路径: {pdf_path}", flush=True)
    else:
        print(f"\n[❌] 实测失败（耗时 {elapsed}s），请检查网络或上方日志。", flush=True)


if __name__ == "__main__":
    main()
