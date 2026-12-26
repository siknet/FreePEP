"""
批量重新下载死链清单中剩余的 18 本教材 (download_broken_books.py)
（已排除《义务教育教科书 语文 一年级下册》）
"""

import os
import sys
import time
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed

from pep_core import PepCatalog, PepDownloader, sanitize_filename, is_valid_pdf

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# 18 本待重下教材匹配条件: (学制关键词, 学科, 年级, 册次关键词)
BROKEN_TARGETS = [
    ("六三", "语文", "二年级", "上册"),
    ("六三", "语文", "二年级", "下册"),
    ("六三", "语文", "三年级", "下册"),
    ("六三", "科学", "三年级", "下册"),
    ("六三", "语文", "七年级", "上册"),
    ("六三", "语文", "七年级", "下册"),
    ("六三", "英语", "七年级", "上册"),
    ("六三", "英语", "七年级", "下册"),
    ("六三", "数学", "七年级", "上册"),
    ("六三", "数学", "七年级", "下册"),
    ("六三", "生物学", "七年级", "上册"),
    ("六三", "生物学", "七年级", "下册"),
    ("六三", "地理", "七年级", "上册"),
    ("六三", "地理", "七年级", "下册"),
    ("六三", "道德与法治", "七年级", "下册"),
    ("六三", "俄语", "八年级", "下册"),
    ("六三", "地理", "八年级", "下册"),
    ("六三", "道德与法治", "八年级", "下册"),
]


def find_target_books():
    all_books = PepCatalog.fetch_and_decrypt_all()
    selected = []
    seen_ids = set()

    for xd_kw, xk, nj, cc in BROKEN_TARGETS:
        matches = [
            b for b in all_books
            if xd_kw in b.get("xd", "")
            and b.get("xk") == xk
            and b.get("nj") == nj
            and cc in f"{b.get('title', '')}{b.get('cc', '')}"
        ]
        if not matches:
            print(f"[!] 未匹配到: {xd} | {xk} | {nj} | {cc}", flush=True)
            continue
        for m in matches:
            if m["id"] not in seen_ids:
                seen_ids.add(m["id"])
                selected.append(m)
    return selected


def main():
    parser = argparse.ArgumentParser(description="重新下载死链清单中的 18 本教材")
    parser.add_argument("-w", "--workers", type=int, default=2, help="并发线程数 (默认: 2)")
    parser.add_argument("-o", "--output", default="./downloads/broken_recheck", help="保存目录")
    parser.add_argument("--hd", action="store_true", help="尝试高清大图 (large)，不可用时自动降级")
    parser.add_argument("--dry-run", action="store_true", help="仅列出匹配到的教材，不执行下载")
    args = parser.parse_args()

    books = find_target_books()
    print(f"[+] 共匹配到 {len(books)} 本待下载教材：", flush=True)
    for idx, b in enumerate(books, 1):
        print(f"  [{idx:2d}] [{b.get('xd')}|{b.get('nj')}] 《{b.get('title')}》 (ID: {b['id']})", flush=True)

    if args.dry_run or not books:
        return

    out_dir = os.path.abspath(args.output)
    os.makedirs(out_dir, exist_ok=True)
    print(f"\n[*] 开始下载，保存目录: {out_dir}，并发数: {args.workers}", flush=True)

    start = time.time()
    ok_count = 0
    fail_list = []

    def worker(item):
        idx, b = item
        sub_dir = os.path.join(
            sanitize_filename(b.get("xd", "其他学段")),
            sanitize_filename((b.get("nj") or "通用").strip() or "通用"),
        )
        pdf_path = downloader.download_book(
            book_id=b["id"],
            custom_title=b.get("title"),
            sub_dir=sub_dir,
            skip_if_exists=True,
            clean_temp=True,
            quiet=True,
            high_res=args.hd,
        )
        return idx, b, pdf_path

    with PepDownloader(headless=True, output_dir=out_dir) as downloader:
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = [executor.submit(worker, (i, b)) for i, b in enumerate(books, 1)]
            for fut in as_completed(futures):
                idx, b, pdf_path = fut.result()
                if pdf_path and is_valid_pdf(pdf_path):
                    ok_count += 1
                    size_mb = round(os.path.getsize(pdf_path) / (1024 * 1024), 2)
                    print(f"[✔] ({ok_count}/{len(books)}) 《{b.get('title')}》 ({size_mb} MB)", flush=True)
                else:
                    fail_list.append(b)
                    print(f"[❌] 《{b.get('title')}》 (ID: {b['id']}) 下载失败", flush=True)

    elapsed = round(time.time() - start, 1)
    print(f"\n[🎉] 执行完毕！耗时 {elapsed}s | 成功 {ok_count}/{len(books)} 本 | 失败 {len(fail_list)} 本", flush=True)


if __name__ == "__main__":
    main()
