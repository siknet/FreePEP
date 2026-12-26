"""
人教社电子教材核心处理库 (pep_core.py)
提供：
1. 全量教材目录获取、解密与多维度条件检索过滤
2. 学段、学科、年级自定义排序与别名标准化规范
3. 缓存清理机制与磁盘空间统计
4. Playwright 自动化过 WAF 滑块验证、HTTP/浏览器混合抓取与 img2pdf 无损合成
"""

import os
import sys
import re
import time
import json
import math
import random
import shutil
import atexit
import base64
import binascii
import threading
import urllib.parse
import urllib.request
from typing import List, Dict, Optional, Callable, Tuple

import httpx
import img2pdf
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from PIL import Image
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT = 15


def get_base_dir() -> str:
    """获取程序运行根目录（兼容源码运行与 PyInstaller 打包后的 exe 环境）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


# 优先加载程序目录下的绿色便携浏览器内核 (browsers/)
_local_browsers = os.path.join(get_base_dir(), "browsers")
if os.path.exists(_local_browsers):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _local_browsers


def sanitize_filename(name: str, default: str = "untitled") -> str:
    """过滤文件名或目录名中的非法字符并去除首尾空白"""
    if not name:
        return default
    cleaned = re.sub(r'[\\/:*?"<>|]', "_", str(name)).strip()
    return cleaned or default


def is_valid_pdf(path: str, min_size: int = 1024) -> bool:
    """校验 PDF 文件是否存在、大小合理且具备标准 %PDF- 文件头"""
    if not path or not os.path.exists(path):
        return False
    try:
        if os.path.getsize(path) < min_size:
            return False
        with open(path, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


def merge_images_to_pdf(image_files: List[str], output_pdf: str) -> bool:
    """使用 img2pdf 无损、低内存地将图片列表合成为 PDF（原子写入），异常时自动回退 Pillow"""
    if not image_files:
        return False

    tmp_pdf = f"{output_pdf}.tmp"
    try:
        with open(tmp_pdf, "wb") as f:
            f.write(img2pdf.convert(image_files))
        os.replace(tmp_pdf, output_pdf)
        return True
    except Exception:
        # 若个别图片存在 alpha 通道或非标准色彩空间，回退到 Pillow 逐页转换
        if os.path.exists(tmp_pdf):
            try:
                os.remove(tmp_pdf)
            except OSError:
                pass
        pil_images = []
        try:
            for img_p in image_files:
                try:
                    with Image.open(img_p) as im:
                        rgb_im = im.convert("RGB") if im.mode != "RGB" else im.copy()
                        pil_images.append(rgb_im)
                except Exception:
                    continue
            if not pil_images:
                return False
            pil_images[0].save(
                tmp_pdf,
                "PDF",
                resolution=100.0,
                save_all=True,
                append_images=pil_images[1:],
            )
            os.replace(tmp_pdf, output_pdf)
            return True
        finally:
            for im in pil_images:
                try:
                    im.close()
                except Exception:
                    pass
            if os.path.exists(tmp_pdf):
                try:
                    os.remove(tmp_pdf)
                except OSError:
                    pass


# 1. 规定的学段默认排序与规范化映射
XD_ORDER = [
    "小学（六三学制）",
    "初中（六三学制）",
    "小学（五四学制）",
    "初中（五·四学制）",
    "高中",
    "培智学校",
    "聋校",
    "盲校（盲文版）",
    "盲校（低视力版）",
]

# 2. 规定的学科前置优先排序列表
XK_ORDER_PREFIX = [
    "语文", "数学", "英语", "物理", "化学", "历史",
    "思想政治", "地理", "生物学", "音乐", "道德与法治",
]

# 3. 规定的年级默认排序
NJ_ORDER = [
    "一年级", "二年级", "三年级", "四年级", "五年级", "六年级",
    "七年级", "八年级", "九年级", "三年级;四年级", "三年级和四年级",
    "五年级;六年级", "五年级和六年级", "专项", "必修", "选择性必修",
]


def normalize_xd(raw_xd: str) -> str:
    """标准化学段名称映射"""
    if not raw_xd:
        return "其他"
    raw_xd = raw_xd.strip()
    if raw_xd == "小学":
        return "小学（六三学制）"
    if raw_xd == "初中":
        return "初中（六三学制）"
    if raw_xd in ["小学（五·四学制）", "小学（五四学制）"]:
        return "小学（五四学制）"
    if raw_xd in ["初中（五·四学制）", "初中（五四学制）"]:
        return "初中（五·四学制）"
    return raw_xd


def sort_xd_key(xd: str) -> Tuple[int, int, str]:
    norm = normalize_xd(xd)
    if norm in XD_ORDER:
        return (0, XD_ORDER.index(norm), norm)
    return (1, 999, norm)


def sort_xk_key(xk: str) -> Tuple[int, int, str]:
    if not xk:
        return (2, 999, "")
    xk = xk.strip()
    if xk in XK_ORDER_PREFIX:
        return (0, XK_ORDER_PREFIX.index(xk), xk)
    return (1, 0, xk)


def sort_nj_key(nj: str) -> Tuple[int, int, str]:
    if not nj:
        return (2, 999, "")
    nj = nj.strip()
    if nj in NJ_ORDER:
        return (0, NJ_ORDER.index(nj), nj)
    return (1, 0, nj)


def map_book_xd(b: dict) -> str:
    """根据教材元数据中的 xd 与 xdtype 精确解析标准化学段"""
    xd = b.get("xd", "").strip()
    xdtype = b.get("xdtype", "").strip()

    if "盲文" in xdtype:
        return "盲校（盲文版）"
    if "低视力" in xdtype:
        return "盲校（低视力版）"
    if "聋校" in xdtype:
        return "聋校"
    if "培智" in xdtype:
        return "培智学校"
    if "六三" in xdtype:
        if xd == "初中":
            return "初中（六三学制）"
        return "小学（六三学制）"
    if "五四" in xdtype:
        if xd == "初中":
            return "初中（五·四学制）"
        return "小学（五四学制）"
    if xd == "高中":
        return "高中"
    if xd == "小学":
        return "小学（六三学制）"
    if xd == "初中":
        return "初中（六三学制）"
    return normalize_xd(xd)


class PepCatalog:
    """人教社教材目录管理器"""

    BASE_URL = "https://jc.pep.com.cn/"
    KEY = b"1234123412ABCDEF"
    IV = b"ABCDEF1234123412"
    LOCAL_CACHE = os.path.join(get_base_dir(), "pep_catalog.json")
    _lock = threading.Lock()

    @classmethod
    def fetch_and_decrypt_all(cls, force_refresh: bool = False) -> List[Dict]:
        """获取并解密全量教材元数据，支持本地缓存与并发安全读取"""
        if not force_refresh and os.path.exists(cls.LOCAL_CACHE):
            with cls._lock:
                try:
                    with open(cls.LOCAL_CACHE, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if isinstance(data, list) and len(data) > 0:
                            for b in data:
                                b["xd"] = map_book_xd(b)
                            return data
                except Exception:
                    pass

        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": cls.BASE_URL,
        }

        # 1. 下载首页定位 chunk-bfbdf2c4 JS (支持兼容压缩无引号属性)
        req = urllib.request.Request(cls.BASE_URL, headers=headers)
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            html = resp.read().decode("utf-8", errors="ignore")

        chunk_match = re.search(r"(/js/chunk-bfbdf2c4\.[a-f0-9]+\.js)", html)
        chunk_path = chunk_match.group(1) if chunk_match else "/js/chunk-bfbdf2c4.b4dfb5d3.js"
        chunk_url = urllib.parse.urljoin(cls.BASE_URL, chunk_path)

        # 2. 获取 JS 内容并提取十六进制密文
        js_req = urllib.request.Request(chunk_url, headers=headers)
        with urllib.request.urlopen(js_req, timeout=REQUEST_TIMEOUT) as resp:
            raw_js = resp.read()

        m = re.search(rb'c\s*=\s*"([A-F0-9]+)"', raw_js)
        if not m:
            m = re.search(rb'var\s+o,\s*c\s*=\s*"([A-F0-9]+)"', raw_js)
        if not m:
            raise ValueError("未能从前端 JS 中匹配到教材数据密文！")

        hex_str = m.group(1).decode("ascii")
        cipher_bytes = binascii.unhexlify(hex_str)

        # 3. AES-128-CBC 解密
        cipher = Cipher(algorithms.AES(cls.KEY), modes.CBC(cls.IV))
        decryptor = cipher.decryptor()
        padded_plain = decryptor.update(cipher_bytes) + decryptor.finalize()

        unpadder = padding.PKCS7(128).unpadder()
        plaintext = unpadder.update(padded_plain) + unpadder.finalize()

        data_json = json.loads(plaintext.decode("utf-8"))
        items = data_json.get("data", [])

        # 精确标准化学段名称
        for b in items:
            b["xd"] = map_book_xd(b)

        # 原子写入缓存到本地
        with cls._lock:
            tmp_cache = f"{cls.LOCAL_CACHE}.tmp"
            with open(tmp_cache, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            os.replace(tmp_cache, cls.LOCAL_CACHE)

        return items

    @classmethod
    def filter_books(
        cls,
        xd: Optional[str] = None,
        xk: Optional[str] = None,
        nj: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> List[Dict]:
        """多条件筛选教材"""
        books = cls.fetch_and_decrypt_all()
        results = []

        target_xd = normalize_xd(xd) if xd else None

        for b in books:
            book_xd = normalize_xd(b.get("xd", ""))
            if target_xd and target_xd != "全部" and book_xd != target_xd:
                continue
            if xk and xk != "全部" and b.get("xk") != xk:
                continue
            if nj and nj != "全部" and b.get("nj") != nj:
                continue
            if keyword:
                kw = keyword.strip().lower()
                full_text = f"{b.get('title', '')} {book_xd} {b.get('xk', '')} {b.get('nj', '')} {b.get('cc', '')}".lower()
                if kw not in full_text:
                    continue
            results.append(b)
        return results

    @classmethod
    def get_structure(cls) -> Dict:
        """获取各学段下的所有学科和年级分类结构（按要求精细排序）"""
        books = cls.fetch_and_decrypt_all()
        structure = {}

        for xd in XD_ORDER:
            structure[xd] = {"subjects": set(), "grades": set()}

        for b in books:
            xd = normalize_xd(b.get("xd", "其他"))
            xk = b.get("xk", "").strip()
            nj = b.get("nj", "").strip()
            if xd not in structure:
                structure[xd] = {"subjects": set(), "grades": set()}
            if xk:
                structure[xd]["subjects"].add(xk)
            if nj:
                structure[xd]["grades"].add(nj)

        output = {}
        for xd in sorted(structure.keys(), key=sort_xd_key):
            val = structure[xd]
            if len(val["subjects"]) == 0 and len(val["grades"]) == 0:
                continue
            output[xd] = {
                "subjects": sorted(list(val["subjects"]), key=sort_xk_key),
                "grades": sorted(list(val["grades"]), key=sort_nj_key),
            }
        return output

    @classmethod
    def clear_cache_files(cls) -> Dict:
        """清理临时缓存目录 temp_pages"""
        temp_dir = os.path.join(get_base_dir(), "temp_pages")
        deleted_count = 0
        total_freed_bytes = 0

        if os.path.exists(temp_dir):
            for root, _dirs, files in os.walk(temp_dir):
                for f in files:
                    fp = os.path.join(root, f)
                    try:
                        total_freed_bytes += os.path.getsize(fp)
                        deleted_count += 1
                    except Exception:
                        pass
            try:
                shutil.rmtree(temp_dir)
            except Exception:
                pass

        os.makedirs(temp_dir, exist_ok=True)
        freed_mb = round(total_freed_bytes / (1024 * 1024), 2)
        return {
            "status": "ok",
            "deleted_count": deleted_count,
            "freed_mb": freed_mb,
            "message": f"成功清理 {deleted_count} 个临时缓存文件，释放 {freed_mb} MB 磁盘空间。",
        }


class PepDownloader:
    """电子教材下载与 PDF 合成器（支持线程级浏览器复用与 Cookie 直连加速）"""

    def __init__(self, headless: bool = True, output_dir: Optional[str] = None, reuse_browser: bool = True):
        self.headless = headless
        self.reuse_browser = reuse_browser
        if not output_dir or output_dir == "./downloads":
            self.output_dir = os.path.join(get_base_dir(), "downloads")
        else:
            self.output_dir = os.path.abspath(output_dir)
        os.makedirs(self.output_dir, exist_ok=True)

        self._local = threading.local()
        self._sessions_lock = threading.Lock()
        self._sessions: List[Tuple[object, object, object]] = []
        atexit.register(self.close)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _get_browser_context(self):
        """获取当前线程复用的 Playwright BrowserContext"""
        session = getattr(self._local, "session", None)
        if session is not None:
            pw, browser, context = session
            try:
                if browser.is_connected():
                    return pw, browser, context, False
            except Exception:
                self._close_thread_session()

        pw = sync_playwright().start()
        browser = pw.chromium.launch(
            headless=self.headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-infobars",
            ],
        )
        context = browser.new_context(
            user_agent=DEFAULT_USER_AGENT,
            viewport={"width": 1366, "height": 768},
            extra_http_headers={"Referer": "https://jc.pep.com.cn/"},
        )
        context.add_init_script(
            """
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.chrome = { runtime: {} };
            """
        )
        if self.reuse_browser:
            self._local.session = (pw, browser, context)
            with self._sessions_lock:
                self._sessions.append((pw, browser, context))
        return pw, browser, context, not self.reuse_browser

    def _close_thread_session(self):
        session = getattr(self._local, "session", None)
        if session is None:
            return
        self._local.session = None
        pw, browser, context = session
        for obj in (context, browser):
            try:
                obj.close()
            except Exception:
                pass
        try:
            pw.stop()
        except Exception:
            pass

    def close(self):
        """释放所有线程缓存的 Playwright 浏览器资源"""
        with self._sessions_lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        self._local.session = None
        for pw, browser, context in sessions:
            for obj in (context, browser):
                try:
                    obj.close()
                except Exception:
                    pass
            try:
                pw.stop()
            except Exception:
                pass

    @staticmethod
    def _emit(msg: str, log_cb: Optional[Callable[[str], None]] = None):
        if log_cb:
            log_cb(msg)
        else:
            print(msg)

    @staticmethod
    def _browser_fetch_image(page, url: str) -> Dict:
        """在浏览器上下文内拉取单页图片并返回状态与 Data URI"""
        return page.evaluate(
            """async (url) => {
                try {
                    const resp = await fetch(url);
                    const ctype = resp.headers.get('content-type') || '';
                    const blob = await resp.blob();
                    return new Promise((resolve) => {
                        const reader = new FileReader();
                        reader.onloadend = () => resolve({
                            status: resp.status,
                            ctype: ctype,
                            data: reader.result
                        });
                        reader.readAsDataURL(blob);
                    });
                } catch (e) {
                    return { status: 500, error: e.toString() };
                }
            }""",
            url,
        )

    @staticmethod
    def _build_http_client(context, referer: str) -> httpx.Client:
        """从 Playwright Context 同步 Cookie 到 httpx.Client 以实现高速直连下载"""
        cookies = {c["name"]: c["value"] for c in context.cookies()}
        return httpx.Client(
            cookies=cookies,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Referer": referer,
            },
            timeout=REQUEST_TIMEOUT,
            follow_redirects=True,
        )

    def _solve_slider(self, page, log_cb: Optional[Callable[[str], None]] = None) -> bool:
        """检测并高可靠破解阿里云 WAF 滑块（支持自动重试与防伪装刷新）"""
        for check_i in range(3):
            try:
                page.wait_for_selector(".btn_slide", timeout=2500)
            except Exception:
                pass

            slider = page.query_selector(".btn_slide")
            if not slider:
                return True

            self._emit(f"[*] 检测到阿里云 WAF 滑块验证码 (第 {check_i + 1} 次尝试)，正在自动滑动破解...", log_cb)

            box = slider.bounding_box()
            scale = page.query_selector(".nc_scale")
            scale_box = scale.bounding_box() if scale else None

            if not (box and scale_box):
                time.sleep(1)
                continue

            start_x = box["x"] + box["width"] / 2
            start_y = box["y"] + box["height"] / 2
            distance = scale_box["width"] - box["width"] + 5

            page.mouse.move(start_x, start_y)
            time.sleep(random.uniform(0.15, 0.25))
            page.mouse.down()
            time.sleep(0.05)

            steps = random.randint(28, 38)
            for i in range(1, steps + 1):
                t = i / steps
                progress = math.sin(t * (math.pi / 2))
                curr_x = start_x + distance * progress + random.uniform(-0.8, 0.8)
                curr_y = start_y + random.uniform(-1.2, 1.2)
                page.mouse.move(curr_x, curr_y)
                time.sleep(random.uniform(0.012, 0.022))

            page.mouse.move(start_x + distance + random.randint(2, 6), start_y)
            time.sleep(0.08)
            page.mouse.up()
            time.sleep(2.5)

            if page.query_selector(".btn_slide") is None:
                self._emit("[+] 滑块验证通过！", log_cb)
                return True

            reload_btn = page.query_selector(".nc_iconfont.btn_refresh, .errloading a, .nc-lang-cnt a")
            if reload_btn:
                try:
                    reload_btn.click()
                    time.sleep(2)
                except Exception:
                    pass

        success = page.query_selector(".btn_slide") is None
        self._emit("[+] 滑块验证通过！" if success else "[-] 滑块验证未通过。", log_cb)
        return success

    def download_book(
        self,
        book_id: str,
        custom_title: Optional[str] = None,
        sub_dir: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        skip_if_exists: bool = True,
        clean_temp: bool = True,
        quiet: bool = False,
        high_res: bool = False,
    ) -> Optional[str]:
        """
        下载单本教材并合成为 PDF
        """
        target_dir = os.path.join(self.output_dir, sub_dir) if sub_dir else self.output_dir
        os.makedirs(target_dir, exist_ok=True)

        # 检查是否已存在完整 PDF（断点续传/跳过机制）
        if custom_title and skip_if_exists:
            safe_title = sanitize_filename(custom_title, f"book_{book_id}")
            target_pdf = os.path.join(target_dir, f"{safe_title}.pdf")
            if is_valid_pdf(target_pdf):
                skip_msg = f"[✔] 本地已存在 《{safe_title}》 ({os.path.getsize(target_pdf) // 1024} KB)，自动跳过。"
                self._emit(skip_msg, log_cb)
                if progress_cb:
                    progress_cb(1, 1, "本地已存在，跳过")
                return target_pdf

        book_url = f"https://book.pep.com.cn/{book_id}/"
        self._emit(f"[*] 准备加载教材: {book_url}", log_cb)

        pw, browser, context, should_close_session = self._get_browser_context()
        page = None
        http_client = None

        try:
            page = context.new_page()
            page.goto(book_url, referer="https://jc.pep.com.cn/", wait_until="networkidle", timeout=30000)
            time.sleep(1.0)

            if "Page Verification" in page.title() or page.query_selector(".btn_slide"):
                self._solve_slider(page, log_cb)
                time.sleep(2.5)

            for _ in range(15):
                has_config = page.evaluate(
                    """() => {
                        return typeof window.bookConfig !== 'undefined' ||
                               typeof window.totalPageCount !== 'undefined' ||
                               document.querySelector('#bookContainer') !== null;
                    }"""
                )
                if has_config:
                    break
                time.sleep(1)

            config_info = page.evaluate(
                """() => {
                    const descMeta = document.querySelector('meta[name="Description"]');
                    const ogMeta = document.querySelector('meta[property="og:title"]');
                    const title = (descMeta ? descMeta.content : '') ||
                                  (ogMeta ? ogMeta.content : '') ||
                                  (window.bookConfig && window.bookConfig.bookTitle) ||
                                  document.title ||
                                  '教材';
                    const total = window.totalPageCount ||
                                  (window.bookConfig && window.bookConfig.totalPageCount) ||
                                  0;
                    return { title, total };
                }"""
            )

            final_title = custom_title or config_info.get("title", f"book_{book_id}")
            safe_title = sanitize_filename(final_title, f"book_{book_id}")
            total_pages = config_info.get("total", 0)

            target_pdf = os.path.join(target_dir, f"{safe_title}.pdf")
            if skip_if_exists and is_valid_pdf(target_pdf):
                skip_msg = f"[✔] 本地已存在 《{safe_title}》 ({os.path.getsize(target_pdf) // 1024} KB)，自动跳过。"
                self._emit(skip_msg, log_cb)
                return target_pdf

            if total_pages == 0:
                self._emit(f"[-] 无法读取教材总页数 (URL: {page.url})", log_cb)
                return None

            res_type = "large" if high_res else "mobile"
            if not quiet:
                mode_str = "高清模式 (large)" if high_res else "普通模式 (mobile)"
                self._emit(f"[+] 教材: 《{safe_title}》 | 规格: {mode_str} | 总页数: {total_pages} 页", log_cb)

            temp_dir = os.path.join(get_base_dir(), "temp_pages", f"{book_id}_{res_type}")
            os.makedirs(temp_dir, exist_ok=True)
            image_files: List[str] = []

            http_client = self._build_http_client(context, book_url)
            use_http_fastpath = True
            downgraded_to_mobile = False

            for page_num in range(1, total_pages + 1):
                active_res_type = "mobile" if downgraded_to_mobile else res_type
                img_url = f"https://book.pep.com.cn/{book_id}/files/{active_res_type}/{page_num}.jpg"
                fallback_url = (
                    f"https://book.pep.com.cn/{book_id}/files/mobile/{page_num}.jpg"
                    if (high_res and not downgraded_to_mobile)
                    else None
                )
                img_path = os.path.join(temp_dir, f"{page_num}.jpg")

                # 本地已有合法 JPEG 则跳过
                if os.path.exists(img_path) and os.path.getsize(img_path) > 15000:
                    with open(img_path, "rb") as f:
                        if f.read(2) == b"\xff\xd8":
                            image_files.append(img_path)
                            if progress_cb:
                                progress_cb(page_num, total_pages, f"第 {page_num}/{total_pages} 页已存在")
                            continue

                download_success = False
                last_status = None
                last_ctype = ""
                for retry in range(4):
                    raw_data: Optional[bytes] = None
                    used_fallback = False

                    # 优先走 Cookie 直连 HTTP 快路径
                    if use_http_fastpath:
                        try:
                            resp = http_client.get(img_url)
                            last_status = resp.status_code
                            last_ctype = resp.headers.get("content-type", "")
                            if resp.status_code == 200 and resp.content[:2] == b"\xff\xd8":
                                raw_data = resp.content
                            elif fallback_url:
                                fb_resp = http_client.get(fallback_url)
                                if fb_resp.status_code == 200 and fb_resp.content[:2] == b"\xff\xd8":
                                    raw_data = fb_resp.content
                                    used_fallback = True
                        except Exception:
                            raw_data = None

                    # 若 HTTP 快路径未拿到合法 JPEG，则走浏览器 fetch
                    if raw_data is None:
                        res = self._browser_fetch_image(page, img_url)
                        last_status = res.get("status")
                        last_ctype = res.get("ctype", "")
                        data_uri = res.get("data", "")
                        if (
                            last_status == 200
                            and data_uri
                            and ("image" in last_ctype or data_uri.startswith("data:image"))
                        ):
                            decoded = base64.b64decode(data_uri.split(",", 1)[1])
                            if decoded[:2] == b"\xff\xd8":
                                raw_data = decoded

                        if raw_data is None and fallback_url:
                            fb_res = self._browser_fetch_image(page, fallback_url)
                            fb_uri = fb_res.get("data", "")
                            if (
                                fb_res.get("status") == 200
                                and fb_uri
                                and ("image" in fb_res.get("ctype", "") or fb_uri.startswith("data:image"))
                            ):
                                decoded = base64.b64decode(fb_uri.split(",", 1)[1])
                                if decoded[:2] == b"\xff\xd8":
                                    raw_data = decoded
                                    used_fallback = True

                        # 若 HTTP 快路径失败但浏览器 fetch 成功，后续不再走 HTTP 快路径
                        if raw_data is not None and use_http_fastpath:
                            use_http_fastpath = False

                    if raw_data is not None:
                        if used_fallback and not downgraded_to_mobile:
                            downgraded_to_mobile = True
                            self._emit(
                                f"  [*] 《{safe_title}》高清大图 (large) 不可用 (status={last_status})，自动降级为普通模式 (mobile)。",
                                log_cb,
                            )
                        with open(img_path, "wb") as f:
                            f.write(raw_data)
                        image_files.append(img_path)
                        size_kb = len(raw_data) // 1024
                        if not quiet:
                            self._emit(f"  -> [{page_num}/{total_pages}] 下载成功 ({size_kb} KB)", log_cb)
                        if progress_cb:
                            progress_cb(page_num, total_pages, f"正在下载: 第 {page_num}/{total_pages} 页")
                        download_success = True
                        break

                    # 触发 WAF 验证码或频控：退避并重新过盾刷新 Cookie
                    use_http_fastpath = False
                    retry_wait = 2.0 * (retry + 1) + random.uniform(0.5, 1.2)
                    self._emit(
                        f"  [!] 《{safe_title}》第 {page_num} 页触发验证码/拦截 "
                        f"(status={last_status}, ctype={last_ctype or 'unknown'}, 重试 {retry + 1}/4，等待 {retry_wait:.1f}s)...",
                        log_cb,
                    )
                    time.sleep(retry_wait)
                    try:
                        page.goto(book_url, referer="https://jc.pep.com.cn/", wait_until="load", timeout=20000)
                        time.sleep(1.2)
                        self._solve_slider(page, log_cb)
                        time.sleep(1.0)
                    except Exception:
                        time.sleep(2)

                if not download_success:
                    self._emit(f"  -> 《{safe_title}》[{page_num}/{total_pages}] 下载失败！", log_cb)

                if not use_http_fastpath:
                    time.sleep(random.uniform(0.15, 0.35))

            if not image_files:
                return None

            if not quiet:
                self._emit(f"[*] 正在无损合成 PDF: {os.path.basename(target_pdf)} ...", log_cb)
            if progress_cb:
                progress_cb(total_pages, total_pages, "正在合成 PDF 文件...")

            if not merge_images_to_pdf(image_files, target_pdf):
                self._emit(f"[-] PDF 合成失败: {target_pdf}", log_cb)
                return None

            if clean_temp and os.path.exists(temp_dir):
                try:
                    shutil.rmtree(temp_dir)
                except Exception:
                    pass

            self._emit(f"[✔] PDF 生成成功: {target_pdf}", log_cb)
            if progress_cb:
                progress_cb(total_pages, total_pages, "下载与合成完成！")

            return target_pdf

        finally:
            if http_client is not None:
                try:
                    http_client.close()
                except Exception:
                    pass
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if should_close_session:
                for obj in (context, browser):
                    try:
                        obj.close()
                    except Exception:
                        pass
                try:
                    pw.stop()
                except Exception:
                    pass
