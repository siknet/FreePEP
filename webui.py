"""
人教社电子教材 WebUI 管理与下载系统 (webui.py)
基于 FastAPI 构建，自带离线样式与实时日志面板，提供与原版网站一致的可视化筛选与一键批量下载体验。
"""

import os
import sys
import time
import socket
import subprocess
import webbrowser
import threading
from typing import List, Dict, Optional
from pydantic import BaseModel
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from pep_core import (
    PepCatalog,
    PepDownloader,
    get_base_dir,
    normalize_xd,
    sanitize_filename,
    is_valid_pdf,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

app = FastAPI(title="人教社电子教材下载器")

DOWNLOAD_DIR = os.path.join(get_base_dir(), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)


def get_book_pdf_path(book: Dict) -> tuple[str, str]:
    """计算教材在本地的归档子目录与完整 PDF 路径"""
    xd = normalize_xd(book.get("xd", "其他学段"))
    nj = (book.get("nj") or "通用").strip() or "通用"
    safe_xd = sanitize_filename(xd, "其他学段")
    safe_nj = sanitize_filename(nj, "通用")
    safe_title = sanitize_filename(book.get("title", f"book_{book.get('id', '')}"))
    sub_dir = os.path.join(safe_xd, safe_nj)
    pdf_path = os.path.join(DOWNLOAD_DIR, sub_dir, f"{safe_title}.pdf")
    return sub_dir, pdf_path


class TaskManager:
    """后台下载队列与状态管理器"""

    def __init__(self):
        self.queue: List[Dict] = []
        self.failed_books: List[Dict] = []
        self.completed_count = 0
        self.is_running = False
        self.current_book: Optional[Dict] = None
        self.current_page = 0
        self.total_pages = 0
        self.status_text = "空闲中"
        self.logs: List[str] = []
        self._lock = threading.Lock()

    def log(self, text: str):
        with self._lock:
            self.logs.append(text)
            if len(self.logs) > 500:
                self.logs.pop(0)

    def get_status(self) -> Dict:
        with self._lock:
            return {
                "is_running": self.is_running,
                "queue_len": len(self.queue),
                "completed_count": self.completed_count,
                "failed_count": len(self.failed_books),
                "current_book": self.current_book,
                "current_page": self.current_page,
                "total_pages": self.total_pages,
                "progress_percent": int((self.current_page / self.total_pages * 100)) if self.total_pages > 0 else 0,
                "status_text": self.status_text,
                "recent_logs": self.logs[-60:],
            }

    def add_tasks(self, books: List[Dict], high_res: bool = False) -> int:
        added = 0
        with self._lock:
            existing_ids = {b["id"] for b in self.queue}
            if self.current_book:
                existing_ids.add(self.current_book["id"])
            for b in books:
                if b["id"] not in existing_ids:
                    item = dict(b)
                    item["_high_res"] = high_res
                    self.queue.append(item)
                    existing_ids.add(b["id"])
                    added += 1
        quality_str = "高清模式" if high_res else "普通模式"
        self.log(f"[*] 已添加 {added} 本教材至下载队列 ({quality_str})。")
        return added

    def clear_queue(self) -> int:
        with self._lock:
            cleared = len(self.queue)
            self.queue.clear()
        self.log(f"[*] 已清空待下载队列（共移除 {cleared} 本）。")
        return cleared

    def retry_failed(self) -> int:
        with self._lock:
            to_retry = list(self.failed_books)
            self.failed_books.clear()
        if not to_retry:
            return 0
        return self.add_tasks(to_retry, high_res=bool(to_retry[0].get("_high_res", False)))

    def run_worker(self):
        """后台单线程顺序执行下载队列中的教材（复用浏览器实例）"""
        downloader = PepDownloader(headless=True, output_dir=DOWNLOAD_DIR, reuse_browser=True)

        while True:
            book_to_download = None
            with self._lock:
                if self.queue:
                    book_to_download = self.queue.pop(0)
                    self.current_book = book_to_download
                    self.is_running = True
                    self.current_page = 0
                    self.total_pages = 0
                    self.status_text = f"正在准备下载《{book_to_download.get('title')}》..."
                else:
                    self.current_book = None
                    self.is_running = False
                    self.current_page = 0
                    self.total_pages = 0
                    if self.failed_books:
                        self.status_text = (
                            f"任务结束（成功 {self.completed_count} 本，失败 {len(self.failed_books)} 本，请查看下方日志）"
                        )
                    elif self.completed_count > 0:
                        self.status_text = f"所有任务已完成（共 {self.completed_count} 本）"
                    else:
                        self.status_text = "空闲中"

            if not book_to_download:
                time.sleep(1)
                continue

            def progress_callback(cur, total, txt):
                with self._lock:
                    self.current_page = cur
                    self.total_pages = total
                    self.status_text = txt

            def log_callback(txt):
                self.log(txt)

            try:
                sub_dir, _ = get_book_pdf_path(book_to_download)
                is_high_res = book_to_download.get("_high_res", False)

                self.log("=" * 50)
                self.log(
                    f"[*] 开始下载教材: [{sub_dir}] 《{book_to_download.get('title')}》 "
                    f"({'高清版' if is_high_res else '普通版'})"
                )
                result_pdf = downloader.download_book(
                    book_id=book_to_download["id"],
                    custom_title=book_to_download.get("title"),
                    sub_dir=sub_dir,
                    progress_cb=progress_callback,
                    log_cb=log_callback,
                    skip_if_exists=True,
                    clean_temp=True,
                    high_res=is_high_res,
                )
                with self._lock:
                    if result_pdf and is_valid_pdf(result_pdf):
                        self.completed_count += 1
                    else:
                        self.failed_books.append(book_to_download)
                        self.logs.append(f"[-] 下载未生成有效 PDF：《{book_to_download.get('title')}》")
            except Exception as e:
                with self._lock:
                    self.failed_books.append(book_to_download)
                self.log(f"[-] 下载异常 ({book_to_download.get('title')}): {e}")

            time.sleep(0.5)


task_manager = TaskManager()

worker_thread = threading.Thread(target=task_manager.run_worker, daemon=True)
worker_thread.start()


class FilterQuery(BaseModel):
    xd: Optional[str] = "全部"
    xk: Optional[str] = "全部"
    nj: Optional[str] = "全部"
    keyword: Optional[str] = ""


class BatchDownloadRequest(BaseModel):
    book_ids: List[str]
    high_res: Optional[bool] = False


@app.get("/api/structure")
def get_structure():
    """获取所有学段、学科、年级的结构（保持严格定制排序）"""
    return PepCatalog.get_structure()


@app.post("/api/books")
def list_books(query: FilterQuery):
    """根据条件筛选教材列表，并附带本地已下载状态"""
    books = PepCatalog.filter_books(
        xd=query.xd,
        xk=query.xk,
        nj=query.nj,
        keyword=query.keyword,
    )
    enriched = []
    for b in books:
        item = dict(b)
        _, pdf_path = get_book_pdf_path(b)
        item["downloaded"] = is_valid_pdf(pdf_path)
        enriched.append(item)
    return {"total": len(enriched), "books": enriched}


@app.get("/api/status")
def get_download_status():
    """轮询当前下载状态与最近日志"""
    return task_manager.get_status()


@app.post("/api/download")
def add_download(req: BatchDownloadRequest):
    """提交下载请求"""
    all_books = {b["id"]: b for b in PepCatalog.fetch_and_decrypt_all()}
    selected = [all_books[bid] for bid in req.book_ids if bid in all_books]
    added = 0
    if selected:
        added = task_manager.add_tasks(selected, high_res=bool(req.high_res))
    return {"status": "ok", "added_count": added}


@app.post("/api/clear_queue")
def clear_queue():
    """清空等待队列"""
    cleared = task_manager.clear_queue()
    return {"status": "ok", "cleared": cleared}


@app.post("/api/retry_failed")
def retry_failed():
    """重试所有失败任务"""
    retried = task_manager.retry_failed()
    return {"status": "ok", "retried": retried}


@app.post("/api/refresh_catalog")
def refresh_catalog():
    """强制重新从官方服务器拉取并解密最新教材目录"""
    try:
        books = PepCatalog.fetch_and_decrypt_all(force_refresh=True)
        return {"status": "ok", "total": len(books)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/api/clear_cache")
def clear_cache():
    """清理本地临时缓存图片"""
    try:
        return PepCatalog.clear_cache_files()
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/api/open_folder")
def open_download_folder():
    """在资源管理器中安全打开下载文件夹"""
    try:
        if sys.platform == "win32":
            os.startfile(DOWNLOAD_DIR)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", DOWNLOAD_DIR])
        else:
            subprocess.Popen(["xdg-open", DOWNLOAD_DIR])
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/", response_class=HTMLResponse)
def index_page():
    """返回离线可用的单文件前端页面"""
    return """<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>人教社中小学电子教材下载系统</title>
    <style>
        :root {
            --bg: #f8fafc;
            --card: #ffffff;
            --border: #e2e8f0;
            --text: #1e293b;
            --muted: #64748b;
            --primary: #2563eb;
            --primary-hover: #1d4ed8;
            --primary-soft: #eff6ff;
            --danger: #dc2626;
            --danger-bg: #fef2f2;
            --success: #059669;
            --success-bg: #ecfdf5;
            --amber: #d97706;
        }
        * { box-sizing: border-box; }
        body {
            margin: 0;
            background: var(--bg);
            color: var(--text);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
            min-height: 100vh;
            display: flex;
            flex-direction: column;
        }
        .header {
            background: var(--card);
            border-bottom: 1px solid var(--border);
            position: sticky;
            top: 0;
            z-index: 30;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
        }
        .container { max-width: 1280px; margin: 0 auto; padding: 0 16px; width: 100%; }
        .header-inner {
            display: flex; align-items: center; justify-content: space-between;
            padding: 12px 0; gap: 12px; flex-wrap: wrap;
        }
        .brand { display: flex; align-items: center; gap: 10px; }
        .brand-icon { font-size: 26px; }
        .brand h1 { margin: 0; font-size: 18px; font-weight: 700; color: #0f172a; }
        .brand p { margin: 2px 0 0; font-size: 12px; color: var(--muted); }
        .btn-group { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
        button {
            font-family: inherit; cursor: pointer; border-radius: 7px;
            font-size: 12px; font-weight: 500; transition: all 0.15s ease;
        }
        .btn {
            padding: 6px 12px; background: #f1f5f9; color: #334155;
            border: 1px solid #cbd5e1; display: inline-flex; align-items: center; gap: 4px;
        }
        .btn:hover:not(:disabled) { background: #e2e8f0; }
        .btn:disabled { opacity: 0.55; cursor: not-allowed; }
        .btn-danger { background: var(--danger-bg); color: var(--danger); border-color: #fecaca; }
        .btn-danger:hover:not(:disabled) { background: #fee2e2; }
        .btn-primary {
            padding: 7px 14px; background: var(--primary); color: #fff;
            border: 1px solid var(--primary); display: inline-flex; align-items: center; gap: 6px;
        }
        .btn-primary:hover:not(:disabled) { background: var(--primary-hover); }
        .btn-primary:disabled { background: #cbd5e1; border-color: #cbd5e1; cursor: not-allowed; }

        main { padding: 20px 0 40px; flex: 1; display: flex; flex-direction: column; gap: 18px; }
        .panel {
            background: var(--card); border: 1px solid var(--border);
            border-radius: 12px; padding: 16px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
        }
        .progress-panel { border-color: #bfdbfe; display: flex; flex-direction: column; gap: 10px; }
        .progress-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
        .status-title { font-size: 14px; font-weight: 600; display: flex; align-items: center; gap: 8px; }
        .status-meta { font-size: 12px; color: var(--muted); display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
        .progress-track { width: 100%; height: 10px; background: #f1f5f9; border-radius: 999px; overflow: hidden; }
        .progress-fill { height: 100%; background: var(--primary); border-radius: 999px; transition: width 0.25s ease; width: 0%; }
        .progress-bottom { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); }

        .log-box {
            margin-top: 4px; background: #0f172a; color: #cbd5e1;
            border-radius: 8px; padding: 10px 12px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
            font-size: 12px; line-height: 1.5; max-height: 180px; overflow-y: auto;
            display: none;
        }
        .log-box.open { display: block; }
        .log-line-err { color: #f87171; }
        .log-line-ok { color: #34d399; }
        .log-line-warn { color: #fbbf24; }

        .search-wrap { position: relative; margin-bottom: 14px; }
        .search-input {
            width: 100%; padding: 10px 14px 10px 36px; border: 1px solid #cbd5e1;
            border-radius: 8px; font-size: 14px; outline: none; transition: border-color 0.15s;
        }
        .search-input:focus { border-color: var(--primary); box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.12); }
        .search-icon { position: absolute; left: 12px; top: 50%; transform: translateY(-50%); color: #94a3b8; font-size: 14px; }

        .filter-row {
            display: flex; align-items: flex-start; gap: 10px;
            padding-top: 10px; margin-top: 10px; border-top: 1px solid #f1f5f9;
        }
        .filter-row:first-of-type { border-top: none; padding-top: 0; margin-top: 0; }
        .filter-label { font-size: 12px; font-weight: 600; color: var(--muted); white-space: nowrap; padding-top: 6px; width: 46px; }
        .pill-list { display: flex; flex-wrap: wrap; gap: 6px; max-height: 100px; overflow-y: auto; }
        .pill {
            padding: 4px 10px; font-size: 12px; border-radius: 6px;
            background: #f1f5f9; border: 1px solid #e2e8f0; color: #334155;
        }
        .pill:hover { background: #e2e8f0; }
        .pill.active { background: var(--primary); border-color: var(--primary); color: #fff; font-weight: 600; }

        .toolbar {
            display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
            gap: 12px; padding: 12px 16px; font-size: 12px;
        }
        .toolbar-left, .toolbar-right { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
        .check-label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; user-select: none; }
        .hd-toggle {
            background: #f8fafc; border: 1px solid var(--border); padding: 5px 10px; border-radius: 6px;
        }

        .grid {
            display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px;
        }
        @media (max-width: 1024px) { .grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
        @media (max-width: 768px) { .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
        @media (max-width: 480px) { .grid { grid-template-columns: 1fr; } }

        .book-card {
            background: var(--card); border: 1px solid var(--border); border-radius: 12px;
            padding: 12px; display: flex; flex-direction: column; justify-content: space-between;
            gap: 10px; position: relative; transition: box-shadow 0.15s, border-color 0.15s;
        }
        .book-card:hover { box-shadow: 0 4px 12px rgba(15, 23, 42, 0.07); }
        .book-card.selected { border-color: var(--primary); box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.15); }
        .card-check { position: absolute; top: 16px; left: 16px; z-index: 10; width: 16px; height: 16px; cursor: pointer; }
        .downloaded-badge {
            position: absolute; top: 16px; right: 16px; z-index: 10;
            background: var(--success-bg); color: var(--success); border: 1px solid #a7f3d0;
            font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 999px;
        }
        .cover-wrap {
            aspect-ratio: 3 / 4; background: #f1f5f9; border-radius: 8px;
            overflow: hidden; display: flex; align-items: center; justify-content: center;
        }
        .cover-wrap img { width: 100%; height: 100%; object-fit: contain; padding: 4px; }
        .tags { display: flex; flex-wrap: wrap; gap: 4px; }
        .tag { font-size: 11px; font-weight: 500; padding: 2px 6px; border-radius: 4px; }
        .tag-xd { background: #eff6ff; color: #2563eb; }
        .tag-xk { background: #ecfdf5; color: #059669; }
        .tag-nj { background: #f5f3ff; color: #7c3aed; }
        .book-title {
            margin: 0; font-size: 13px; font-weight: 600; color: #1e293b; line-height: 1.45;
            display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
        }
        .card-actions {
            padding-top: 8px; border-top: 1px solid #f1f5f9;
            display: flex; align-items: center; justify-content: space-between;
        }
        .read-link { font-size: 12px; color: var(--muted); text-decoration: none; }
        .read-link:hover { color: var(--primary); }
        .empty-state { grid-column: 1 / -1; text-align: center; padding: 48px 16px; color: #94a3b8; font-size: 14px; }
        .spin { display: inline-block; animation: spin 1s linear infinite; }
        @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    </style>
</head>
<body>
    <header class="header">
        <div class="container header-inner">
            <div class="brand">
                <span class="brand-icon">📚</span>
                <div>
                    <h1>人教社电子教材下载器</h1>
                    <p>免滑块验证 · 无损 PDF 合成 · 支持离线界面与断点续传</p>
                </div>
            </div>
            <div class="btn-group">
                <button onclick="clearCache()" id="clearCacheBtn" class="btn btn-danger" title="删除临时页面下载缓存">🗑️ 清理缓存</button>
                <button onclick="refreshCatalog()" id="refreshBtn" class="btn"><span id="refreshIcon">🔄</span> 同步最新目录</button>
                <button onclick="openDownloadFolder()" class="btn">📁 打开保存目录</button>
            </div>
        </div>
    </header>

    <main class="container">
        <section class="panel progress-panel">
            <div class="progress-top">
                <div class="status-title">
                    <span id="spinner" class="spin" style="display:none;">⚙️</span>
                    <span id="currentTaskTitle">当前状态: 空闲中</span>
                </div>
                <div class="status-meta">
                    <span>队列等待: <b id="queueCount" style="color:var(--primary);">0</b> 本</span>
                    <span>已完成: <b id="completedCount" style="color:var(--success);">0</b> 本</span>
                    <span id="failedWrap" style="display:none;">失败: <b id="failedCount" style="color:var(--danger);">0</b> 本
                        <button onclick="retryFailed()" class="btn" style="padding:2px 8px;margin-left:4px;">🔁 重试失败</button>
                    </span>
                    <button onclick="clearQueue()" id="clearQueueBtn" class="btn" style="display:none;padding:2px 8px;">🧹 清空队列</button>
                    <button onclick="toggleLogs()" id="toggleLogBtn" class="btn" style="padding:2px 8px;">📜 查看日志</button>
                </div>
            </div>

            <div class="progress-track">
                <div id="progressBar" class="progress-fill"></div>
            </div>

            <div class="progress-bottom">
                <span id="statusDetail">就绪</span>
                <span id="progressPercent">0%</span>
            </div>

            <div id="logBox" class="log-box"></div>
        </section>

        <section class="panel">
            <div class="search-wrap">
                <span class="search-icon">🔍</span>
                <input type="text" id="searchInput" class="search-input"
                       placeholder="全局搜索教材（例如：必修一、高一语文、道德与法治...）"
                       oninput="onSearchChange()">
            </div>

            <div class="filter-row">
                <span class="filter-label">学段：</span>
                <div id="xdPills" class="pill-list"></div>
            </div>
            <div class="filter-row">
                <span class="filter-label">学科：</span>
                <div id="xkPills" class="pill-list"></div>
            </div>
            <div class="filter-row">
                <span class="filter-label">年级：</span>
                <div id="njPills" class="pill-list"></div>
            </div>
        </section>

        <section class="panel toolbar">
            <div class="toolbar-left">
                <label class="check-label">
                    <input type="checkbox" id="selectAllCheckbox" onchange="toggleSelectAll()">
                    <span style="font-weight:600;">全选当前筛选</span>
                </label>
                <label class="check-label">
                    <input type="checkbox" id="hideDownloadedToggle" onchange="renderBookGrid(); updateSelectionUI();">
                    <span>仅看未下载</span>
                </label>
                <span style="color:var(--muted);">已找到 <b id="totalBooksCount" style="color:var(--text);">0</b> 本教材</span>
                <span style="color:var(--muted);">已选中 <b id="selectedCount" style="color:var(--primary);">0</b> 本</span>
            </div>

            <div class="toolbar-right">
                <label class="check-label hd-toggle" title="开启后将抓取 large 高清切片原图（若该教材无高清原图则自动降级为普通版）">
                    <input type="checkbox" id="highResToggle">
                    <span>🌟 下载高清原图版本 (large)</span>
                </label>
                <button onclick="downloadSelected()" id="batchBtn" disabled class="btn-primary">
                    📥 一键批量下载已选教材
                </button>
            </div>
        </section>

        <section id="bookGrid" class="grid"></section>
    </main>

    <script>
        let structure = {};
        let currentXd = "全部";
        let currentXk = "全部";
        let currentNj = "全部";
        let currentSearch = "";
        let currentBooks = [];
        let selectedBookIds = new Set();
        let logsOpen = false;

        function escapeHtml(str) {
            return String(str ?? "")
                .replace(/&/g, "&amp;")
                .replace(/</g, "&lt;")
                .replace(/>/g, "&gt;")
                .replace(/"/g, "&quot;")
                .replace(/'/g, "&#39;");
        }

        async function init() {
            const res = await fetch('/api/structure');
            structure = await res.json();
            renderFilters();
            await fetchBooks();
            setInterval(pollStatus, 1500);
        }

        function renderPillGroup(containerId, items, activeValue, onSelect) {
            const container = document.getElementById(containerId);
            container.innerHTML = "";
            items.forEach(val => {
                const btn = document.createElement("button");
                btn.className = "pill" + (val === activeValue ? " active" : "");
                btn.textContent = val;
                btn.addEventListener("click", () => onSelect(val));
                container.appendChild(btn);
            });
        }

        function renderFilters() {
            const xds = ["全部", ...Object.keys(structure)];
            renderPillGroup("xdPills", xds, currentXd, selectXd);

            let subjects = [];
            if (currentXd === "全部") {
                const sSet = new Set();
                Object.values(structure).forEach(item => item.subjects.forEach(s => sSet.add(s)));
                const orderPrefix = ['语文', '数学', '英语', '物理', '化学', '历史', '思想政治', '地理', '生物学', '音乐', '道德与法治'];
                subjects = ["全部", ...Array.from(sSet).sort((a, b) => {
                    const ia = orderPrefix.indexOf(a), ib = orderPrefix.indexOf(b);
                    if (ia !== -1 && ib !== -1) return ia - ib;
                    if (ia !== -1) return -1;
                    if (ib !== -1) return 1;
                    return a.localeCompare(b, 'zh');
                })];
            } else {
                subjects = ["全部", ...(structure[currentXd]?.subjects || [])];
            }
            renderPillGroup("xkPills", subjects, currentXk, selectXk);

            let grades = [];
            if (currentXd === "全部") {
                const gSet = new Set();
                Object.values(structure).forEach(item => item.grades.forEach(g => gSet.add(g)));
                const orderNj = ['一年级', '二年级', '三年级', '四年级', '五年级', '六年级', '七年级', '八年级', '九年级', '三年级;四年级', '五年级;六年级', '专项', '必修', '选择性必修'];
                grades = ["全部", ...Array.from(gSet).sort((a, b) => {
                    const ia = orderNj.indexOf(a), ib = orderNj.indexOf(b);
                    if (ia !== -1 && ib !== -1) return ia - ib;
                    if (ia !== -1) return -1;
                    if (ib !== -1) return 1;
                    return a.localeCompare(b, 'zh');
                })];
            } else {
                grades = ["全部", ...(structure[currentXd]?.grades || [])];
            }
            renderPillGroup("njPills", grades, currentNj, selectNj);
        }

        async function selectXd(xd) {
            currentXd = xd;
            currentXk = "全部";
            currentNj = "全部";
            renderFilters();
            await fetchBooks();
        }

        async function selectXk(xk) {
            currentXk = xk;
            renderFilters();
            await fetchBooks();
        }

        async function selectNj(nj) {
            currentNj = nj;
            renderFilters();
            await fetchBooks();
        }

        let debounceTimer;
        function onSearchChange() {
            clearTimeout(debounceTimer);
            debounceTimer = setTimeout(() => {
                currentSearch = document.getElementById('searchInput').value.trim();
                fetchBooks();
            }, 300);
        }

        async function fetchBooks() {
            const res = await fetch('/api/books', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ xd: currentXd, xk: currentXk, nj: currentNj, keyword: currentSearch })
            });
            const data = await res.json();
            currentBooks = data.books || [];
            renderBookGrid();
            updateSelectionUI();
        }

        function getVisibleBooks() {
            const hideDownloaded = document.getElementById('hideDownloadedToggle')?.checked;
            return hideDownloaded ? currentBooks.filter(b => !b.downloaded) : currentBooks;
        }

        function renderBookGrid() {
            const grid = document.getElementById('bookGrid');
            const visibleBooks = getVisibleBooks();
            document.getElementById('totalBooksCount').innerText = visibleBooks.length;

            if (visibleBooks.length === 0) {
                grid.innerHTML = '<div class="empty-state">没有找到符合条件的教材，请尝试重置筛选条件或更改搜索词。</div>';
                return;
            }

            grid.innerHTML = visibleBooks.map(b => {
                const isSelected = selectedBookIds.has(b.id);
                const safeId = escapeHtml(b.id);
                const safeTitle = escapeHtml(b.title);
                const safeThumb = escapeHtml(b.thumb || 'https://www.pep.com.cn/images/bg_hp_pep2022.png');
                return `
                <div class="book-card ${isSelected ? 'selected' : ''}" data-id="${safeId}">
                    <input type="checkbox" class="card-check" ${isSelected ? 'checked' : ''} data-action="toggle" data-id="${safeId}">
                    ${b.downloaded ? '<span class="downloaded-badge">✅ 已下载</span>' : ''}
                    <div>
                        <div class="cover-wrap">
                            <img src="${safeThumb}" alt="${safeTitle}" loading="lazy"
                                 onerror="this.src='https://jc.pep.com.cn/img/banner_pc.18312502.png'">
                        </div>
                        <div class="tags" style="margin-top:8px;">
                            <span class="tag tag-xd">${escapeHtml(b.xd)}</span>
                            <span class="tag tag-xk">${escapeHtml(b.xk)}</span>
                            <span class="tag tag-nj">${escapeHtml(b.nj)}${escapeHtml(b.cc || '')}</span>
                        </div>
                        <h3 class="book-title" style="margin-top:6px;" title="${safeTitle}">${safeTitle}</h3>
                    </div>
                    <div class="card-actions">
                        <a href="https://book.pep.com.cn/${encodeURIComponent(b.id)}/" target="_blank" rel="noopener" class="read-link">👁️ 在线阅读</a>
                        <button class="btn" data-action="download" data-id="${safeId}">📥 下载 PDF</button>
                    </div>
                </div>`;
            }).join('');
        }

        document.getElementById('bookGrid').addEventListener('change', (e) => {
            if (e.target.dataset.action === 'toggle') {
                toggleBookSelection(e.target.dataset.id);
            }
        });
        document.getElementById('bookGrid').addEventListener('click', (e) => {
            const btn = e.target.closest('button[data-action="download"]');
            if (btn) downloadSingle(btn.dataset.id);
        });

        function toggleBookSelection(id) {
            if (selectedBookIds.has(id)) selectedBookIds.delete(id);
            else selectedBookIds.add(id);
            renderBookGrid();
            updateSelectionUI();
        }

        function toggleSelectAll() {
            const selectAll = document.getElementById('selectAllCheckbox').checked;
            const visibleBooks = getVisibleBooks();
            visibleBooks.forEach(b => {
                if (selectAll) selectedBookIds.add(b.id);
                else selectedBookIds.delete(b.id);
            });
            renderBookGrid();
            updateSelectionUI();
        }

        function updateSelectionUI() {
            const count = selectedBookIds.size;
            document.getElementById('selectedCount').innerText = count;
            document.getElementById('batchBtn').disabled = (count === 0);
            const selectAllCheckbox = document.getElementById('selectAllCheckbox');
            const visibleBooks = getVisibleBooks();
            selectAllCheckbox.checked = visibleBooks.length > 0 && visibleBooks.every(b => selectedBookIds.has(b.id));
        }

        async function downloadSingle(id) {
            const highRes = document.getElementById('highResToggle')?.checked || false;
            await fetch('/api/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ book_ids: [id], high_res: highRes })
            });
            pollStatus();
        }

        async function downloadSelected() {
            const ids = Array.from(selectedBookIds);
            if (ids.length === 0) return;
            const highRes = document.getElementById('highResToggle')?.checked || false;
            await fetch('/api/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ book_ids: ids, high_res: highRes })
            });
            selectedBookIds.clear();
            updateSelectionUI();
            renderBookGrid();
            pollStatus();
        }

        async function clearQueue() {
            await fetch('/api/clear_queue', { method: 'POST' });
            pollStatus();
        }

        async function retryFailed() {
            await fetch('/api/retry_failed', { method: 'POST' });
            pollStatus();
        }

        function toggleLogs() {
            logsOpen = !logsOpen;
            const box = document.getElementById('logBox');
            const btn = document.getElementById('toggleLogBtn');
            box.classList.toggle('open', logsOpen);
            btn.textContent = logsOpen ? '📜 收起日志' : '📜 查看日志';
            if (logsOpen) box.scrollTop = box.scrollHeight;
        }

        async function refreshCatalog() {
            const btn = document.getElementById('refreshBtn');
            const icon = document.getElementById('refreshIcon');
            icon.classList.add('spin');
            btn.disabled = true;
            try {
                const res = await fetch('/api/refresh_catalog', { method: 'POST' });
                const data = await res.json();
                if (data.status === 'ok') {
                    alert(`✅ 目录同步成功！共获取到 ${data.total} 本教材。`);
                    await init();
                } else {
                    alert('[-] 同步失败: ' + data.message);
                }
            } catch (e) {
                alert('[-] 网络请求异常: ' + e);
            } finally {
                icon.classList.remove('spin');
                btn.disabled = false;
            }
        }

        async function clearCache() {
            if (!confirm('确定要清理本地下载临时缓存（temp_pages）吗？\\n这不会影响已生成的 PDF 文件。')) return;
            try {
                const res = await fetch('/api/clear_cache', { method: 'POST' });
                const data = await res.json();
                if (data.status === 'ok') alert(`✅ ${data.message}`);
                else alert('[-] 清理失败: ' + data.message);
            } catch (e) {
                alert('[-] 清理失败: ' + e);
            }
        }

        async function openDownloadFolder() {
            await fetch('/api/open_folder', { method: 'POST' });
        }

        let lastWasRunning = false;
        async function pollStatus() {
            try {
                const res = await fetch('/api/status');
                const st = await res.json();

                document.getElementById('queueCount').innerText = st.queue_len;
                document.getElementById('completedCount').innerText = st.completed_count || 0;
                document.getElementById('spinner').style.display = st.is_running ? 'inline-block' : 'none';
                document.getElementById('clearQueueBtn').style.display = st.queue_len > 0 ? 'inline-flex' : 'none';

                const failedWrap = document.getElementById('failedWrap');
                if (st.failed_count > 0) {
                    failedWrap.style.display = 'inline-flex';
                    document.getElementById('failedCount').innerText = st.failed_count;
                    if (!logsOpen) toggleLogs();
                } else {
                    failedWrap.style.display = 'none';
                }

                if (st.current_book) {
                    document.getElementById('currentTaskTitle').innerText = `正在下载: 《${st.current_book.title}》`;
                    document.getElementById('statusDetail').innerText = `${st.status_text} (${st.current_page}/${st.total_pages} 页)`;
                } else {
                    document.getElementById('currentTaskTitle').innerText = `当前状态: ${st.status_text}`;
                    document.getElementById('statusDetail').innerText = st.is_running ? '正在处理...' : '就绪';
                }

                document.getElementById('progressBar').style.width = `${st.progress_percent}%`;
                document.getElementById('progressPercent').innerText = `${st.progress_percent}%`;

                const logBox = document.getElementById('logBox');
                if (Array.isArray(st.recent_logs)) {
                    const wasAtBottom = logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 30;
                    logBox.innerHTML = st.recent_logs.map(line => {
                        let cls = '';
                        if (line.includes('[-]') || line.includes('失败') || line.includes('异常')) cls = 'log-line-err';
                        else if (line.includes('[✔]') || line.includes('[+]') || line.includes('成功')) cls = 'log-line-ok';
                        else if (line.includes('[!]')) cls = 'log-line-warn';
                        return `<div class="${cls}">${escapeHtml(line)}</div>`;
                    }).join('');
                    if (wasAtBottom && logsOpen) logBox.scrollTop = logBox.scrollHeight;
                }

                if (lastWasRunning && !st.is_running) {
                    fetchBooks();
                }
                lastWasRunning = st.is_running;
            } catch (e) {}
        }

        window.onload = init;
    </script>
</body>
</html>"""


def main():
    def is_port_in_use(p):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect_ex(("127.0.0.1", p)) == 0

    default_port = 8000 if not is_port_in_use(8000) else 8080
    port = int(os.environ.get("PORT", default_port))
    url = f"http://127.0.0.1:{port}"
    print("=" * 65)
    print("      🚀 人教社电子教材 WebUI 服务器正在启动...")
    print(f"      🔗 请在浏览器打开: {url}")
    print("=" * 65)

    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
