#!/usr/bin/env python3
"""web_crawler_enhanced

Enhanced site downloader and monitor that provides a modern CustomTkinter GUI,
background page change monitoring, Windows tray minimizing, and toast notifications.
"""

import argparse
import hashlib
import logging
import mimetypes
import os
import re
import shutil
import sys
import threading
import time
import json
import queue as py_queue
import zipfile
import http.server
import socketserver
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse, urldefrag

import requests
from bs4 import BeautifulSoup
from urllib import robotparser

# Try importing GUI elements
try:
    import customtkinter
    from PIL import Image
    from pystray import Icon as TrayIcon, Menu as TrayMenu, MenuItem as TrayMenuItem
    from monitor_engine import MonitorEngine, send_toast
    GUI_AVAILABLE = True
except ImportError as e:
    GUI_AVAILABLE = False
    logging.warning(f"GUI packages not fully available: {e}. Only CLI mode is supported.")

AssetMap = Dict[str, Path]
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = SCRIPT_DIR / "downloaded-sites"
SETTINGS_FILE = SCRIPT_DIR / "app_settings.json"


def to_portable_path(path_val) -> str:
    if not path_val:
        return ""
    path = Path(path_val)
    try:
        rel = path.relative_to(SCRIPT_DIR)
        return "./" + rel.as_posix()
    except Exception:
        pass
    return str(path)


def from_portable_path(path_str: str) -> Path:
    if not path_str:
        return SCRIPT_DIR
    if path_str.startswith("./") or path_str.startswith(".\\"):
        return (SCRIPT_DIR / path_str).resolve()
    p = Path(path_str)
    if not p.is_absolute():
        return (SCRIPT_DIR / p).resolve()
    return p.resolve()



def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Enhanced web crawler for offline archiving")
    parser.add_argument("start_url", nargs="?", help="Starting URL to clone")
    parser.add_argument("output_dir", nargs="?", help="Output folder")
    parser.add_argument("--max-pages", type=int, default=0, help="Maximum number of HTML pages to fetch (0 = unlimited)")
    parser.add_argument("--max-depth", type=int, default=5, help="Maximum crawl depth (0 = start page only)")
    parser.add_argument("--delay", type=float, default=0.5, help="Minimum delay in seconds between requests")
    parser.add_argument("--html-workers", type=int, default=4, help="HTML fetcher threads")
    parser.add_argument("--asset-workers", type=int, default=12, help="Parallel asset downloader threads")
    parser.add_argument("--respect-robots", action="store_true", default=True, help="Respect robots.txt (default true)")
    parser.add_argument("--no-respect-robots", dest="respect_robots", action="store_false", help="Ignore robots.txt")
    parser.add_argument("--copies", type=int, default=1, help="Duplicate downloads into numbered folders")
    parser.add_argument("--loop", action="store_true", help="When set, delete and restart a copy after it finishes")
    parser.add_argument("--verbose", action="store_true", help="Enable debug log output")
    parser.add_argument("--gui", action="store_true", help="Launch the GUI instead of running on the CLI")
    parser.add_argument("--user-agent", default="WebCrawlerEnhanced/1.0", help="Custom User-Agent string")
    parser.add_argument("--headers", help="Custom headers as 'Name:Value,Name2:Value2'")
    parser.add_argument("--cookies", help="Custom cookies as 'name=value;name2=value2'")
    parser.add_argument("--domain-scope", choices=["host", "subdomain", "parent_domain", "any"], default="host", help="Crawl scope domain filter")
    parser.add_argument("--complete-clone", action="store_true", help="Mirror the website with maximum assets and settings")
    parser.add_argument("--render-js", action="store_true", help="Render dynamic JavaScript contents using Selenium")
    return parser.parse_args()


class PreviewServerManager:
    _server: Optional[socketserver.TCPServer] = None
    _thread: Optional[threading.Thread] = None
    _port: int = 8080
    _directory: Optional[Path] = None

    @classmethod
    def start_server(cls, directory: Path) -> int:
        if cls._server is not None:
            if cls._directory == directory:
                return cls._port
            else:
                cls.stop_server()

        cls._directory = directory
        port = 8080
        while port < 9000:
            try:
                class Handler(http.server.SimpleHTTPRequestHandler):
                    # Override extensions_map to avoid Windows Registry conflicts
                    extensions_map = http.server.SimpleHTTPRequestHandler.extensions_map.copy()
                    extensions_map.update({
                        '': 'application/octet-stream',
                        '.html': 'text/html',
                        '.htm': 'text/html',
                        '.css': 'text/css',
                        '.js': 'application/javascript',
                        '.mjs': 'application/javascript',
                        '.json': 'application/json',
                        '.png': 'image/png',
                        '.jpg': 'image/jpeg',
                        '.jpeg': 'image/jpeg',
                        '.gif': 'image/gif',
                        '.svg': 'image/svg+xml',
                        '.ico': 'image/x-icon',
                        '.webp': 'image/webp',
                        '.woff': 'font/woff',
                        '.woff2': 'font/woff2',
                        '.ttf': 'font/ttf',
                        '.otf': 'font/otf',
                    })
                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, directory=str(directory), **kwargs)
                cls._server = socketserver.TCPServer(("", port), Handler)
                cls._port = port
                break
            except OSError:
                port += 1
        
        if cls._server is None:
            raise RuntimeError("Could not find an available port to start preview server.")
            
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()
        return cls._port

    @classmethod
    def stop_server(cls):
        if cls._server:
            try:
                cls._server.shutdown()
                cls._server.server_close()
            except Exception:
                pass
            cls._server = None
        if cls._thread:
            cls._thread.join(timeout=1.0)
            cls._thread = None


def parse_headers_str(headers_str: str) -> dict:
    headers = {}
    if not headers_str or not headers_str.strip():
        return headers
    for part in headers_str.split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            headers[k.strip()] = v.strip()
    return headers


def parse_cookies_str(cookies_str: str) -> dict:
    cookies = {}
    if not cookies_str or not cookies_str.strip():
        return cookies
    for part in cookies_str.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            cookies[k.strip()] = v.strip()
    return cookies


def post_process_css_text(
    css_text: str,
    css_url: str,
    url_map: AssetMap,
    downloaded: Set[str],
    output_dir: Path,
    rel_base: Path,
    base_netloc: str
) -> str:
    pattern = re.compile(r"url\(([^)]+)\)", re.IGNORECASE)

    def repl(match):
        raw = match.group(1).strip().strip('"\'')
        if raw.startswith(("data:", "mailto:")):
            return match.group(0)
        normalized = normalize_url(css_url, raw, base_netloc, allow_external=True)
        if not normalized:
            return match.group(0)
        if normalized in downloaded:
            rel = Path(os.path.relpath(output_dir / url_map[normalized], (output_dir / rel_base).parent))
            return f"url({rel.as_posix()})"
        else:
            parsed_raw = urlparse(raw)
            if not parsed_raw.scheme:
                abs_url = urljoin(css_url, raw)
                return f"url('{abs_url}')"
            return match.group(0)

    return pattern.sub(repl, css_text)


def post_process_css_file(
    file_path: Path,
    css_url: str,
    url_map: AssetMap,
    downloaded: Set[str],
    output_dir: Path,
    base_netloc: str
) -> None:
    if not file_path.exists():
        return
    try:
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        rewritten = post_process_css_text(content, css_url, url_map, downloaded, output_dir, url_map[css_url], base_netloc)
        file_path.write_text(rewritten, encoding="utf-8")
    except Exception as e:
        logging.error("Failed to post-process CSS %s: %s", file_path, e)


def post_process_html(
    file_path: Path,
    current_url: str,
    url_map: AssetMap,
    downloaded: Set[str],
    output_dir: Path,
    base_netloc: str,
    domain_scope: str = "host"
) -> None:
    if not file_path.exists():
        return
    try:
        content = file_path.read_bytes()
        soup = BeautifulSoup(content, "html.parser")
        current_rel = url_map[current_url]
        
        def replace(el, attr, is_asset=False):
            val = el.get(attr)
            if not val:
                return
            normalized = normalize_url(current_url, val, base_netloc, allow_external=is_asset, domain_scope=domain_scope)
            if normalized and normalized in downloaded:
                rel = Path(os.path.relpath(output_dir / url_map[normalized], (output_dir / current_rel).parent))
                el[attr] = rel.as_posix()
            else:
                parsed_val = urlparse(val)
                if not parsed_val.scheme:
                    el[attr] = urljoin(current_url, val)
                    
        for tag, attr, asset in [
            ("a", "href", False),
            ("link", "href", True),
            ("script", "src", True),
            ("img", "src", True),
            ("source", "src", True),
            ("video", "src", True),
            ("audio", "src", True),
            ("iframe", "src", False),
            ("object", "data", True),
            ("embed", "src", True),
        ]:
            for el in soup.find_all(tag):
                replace(el, attr, asset)
                
        for el in soup.find_all(["img", "source"]):
            for attr in ["srcset", "data-srcset"]:
                srcset = el.get(attr)
                if not srcset:
                    continue
                parts = []
                for part in [p.strip() for p in srcset.split(",") if p.strip()]:
                    token = part.split()[0]
                    normalized = normalize_url(current_url, token, base_netloc, allow_external=True)
                    if normalized and normalized in downloaded:
                        rel = Path(os.path.relpath(output_dir / url_map[normalized], (output_dir / current_rel).parent))
                        suffix = " ".join(part.split()[1:])
                        parts.append(" ".join(filter(None, [rel.as_posix(), suffix])))
                    else:
                        parsed_token = urlparse(token)
                        if not parsed_token.scheme:
                            token_abs = urljoin(current_url, token)
                            suffix = " ".join(part.split()[1:])
                            parts.append(" ".join(filter(None, [token_abs, suffix])))
                        else:
                            parts.append(part)
                el[attr] = ", ".join(parts)
                
        for el in soup.find_all(style=True):
            text = el.get("style")
            if text:
                rewritten = post_process_css_text(text, current_url, url_map, downloaded, output_dir, current_rel, base_netloc)
                el["style"] = rewritten
                
        for style in soup.find_all("style"):
            text = style.string or style.get_text()
            if text:
                rewritten = post_process_css_text(text, current_url, url_map, downloaded, output_dir, current_rel, base_netloc)
                style.clear()
                style.append(rewritten)
                
        file_path.write_bytes(soup.encode("utf-8"))
    except Exception as e:
        logging.error("Failed to post-process HTML %s: %s", file_path, e)


def resolve_output_dir(output_dir_arg: Optional[str]) -> Path:
    if output_dir_arg:
        target = Path(output_dir_arg)
        if not target.is_absolute():
            target = SCRIPT_DIR / target
    else:
        target = DEFAULT_OUTPUT_DIR
    return target.resolve()


class RateLimiter:
    def __init__(self, delay: float):
        self.delay = delay
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def wait(self):
        with self._lock:
            now = time.time()
            diff = now - self._last_ts
            if diff < self.delay:
                time.sleep(self.delay - diff)
            self._last_ts = time.time()


class CrawlControl:
    def __init__(self):
        self._stop = threading.Event()
        self._pause = threading.Event()

    def stop(self):
        self._stop.set()

    def pause(self):
        self._pause.set()

    def resume(self):
        self._pause.clear()

    def is_stopped(self) -> bool:
        return self._stop.is_set()

    def wait_if_paused(self):
        while self._pause.is_set() and not self.is_stopped():
            time.sleep(0.05)


def load_robots(start_url: str, user_agent: str, respect: bool) -> Optional[robotparser.RobotFileParser]:
    if not respect:
        return None
    parsed = urlparse(start_url)
    rp = robotparser.RobotFileParser()
    rp.set_url(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
    try:
        rp.read()
        return rp
    except Exception:
        logging.warning("Couldn't read robots.txt for %s", start_url)
        return None


def is_allowed_by_robots(url: str, rp: Optional[robotparser.RobotFileParser], respect: bool, user_agent: str) -> bool:
    if not respect or rp is None:
        return True
    try:
        return rp.can_fetch(user_agent, url)
    except Exception:
        return True


def get_root_domain(netloc: str) -> str:
    parts = netloc.lower().split(":")[0].split(".")
    if len(parts) >= 2:
        if len(parts) >= 3 and parts[-2] in ("co", "com", "net", "org", "gov", "edu", "ac"):
            return ".".join(parts[-3:])
        return ".".join(parts[-2:])
    return netloc


def is_in_domain_scope(netloc: str, base_netloc: str, scope: str) -> bool:
    n1 = netloc.lower().split(":")[0]
    n2 = base_netloc.lower().split(":")[0]
    
    if scope == "host":
        return n1 == n2
        
    elif scope in ("subdomain", "subdomains"):
        if n1 == n2:
            return True
        if n2.startswith("www."):
            n2_root = n2[4:]
            if n1 == n2_root or n1.endswith("." + n2_root):
                return True
        if n1.endswith("." + n2):
            return True
        return False
        
    elif scope == "parent_domain":
        return get_root_domain(n1) == get_root_domain(n2)
        
    elif scope == "any":
        return True
        
    return False


def normalize_url(base_url: str, link_url: str, base_netloc: str, allow_external: bool = False, domain_scope: str = "host") -> Optional[str]:
    joined = urljoin(base_url, link_url)
    joined, _ = urldefrag(joined)
    parsed = urlparse(joined)
    if not parsed.scheme.startswith("http"):
        return None
    if not allow_external:
        if not is_in_domain_scope(parsed.netloc, base_netloc, domain_scope):
            return None
    return parsed.geturl()



def guess_asset_subdir(ext: str) -> str:
    ext = ext.lower()
    if ext in {".css"}:
        return "assets/css"
    if ext in {".js", ".mjs"}:
        return "assets/js"
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tif", ".tiff"}:
        return "assets/img"
    if ext in {".woff", ".woff2", ".ttf", ".otf", ".eot"}:
        return "assets/fonts"
    if ext in {".mp4", ".webm", ".mp3", ".ogg"}:
        return "assets/media"
    return "assets/misc"


def url_to_local_path(url: str, output_dir: Path, is_html: bool) -> Path:
    parsed = urlparse(url)
    path = parsed.path or "/"
    query = parsed.query
    netloc = parsed.netloc.replace(":", "_")
    
    path_stripped = path.strip("/")
    
    if is_html:
        if not path_stripped or not os.path.splitext(path_stripped)[1]:
            rel_path = Path(path_stripped) / "index.html"
        else:
            rel_path = Path(path_stripped)
        rel = Path(netloc) / rel_path
    else:
        if not path_stripped:
            filename = "file.bin"
            parent_path = Path("")
        else:
            p = Path(path_stripped)
            filename = p.name
            parent_path = p.parent
            
        if query:
            h = hashlib.sha1(query.encode("utf-8")).hexdigest()[:8]
            stem, ext2 = os.path.splitext(filename)
            if not ext2:
                ext2 = ".bin"
            filename = f"{stem}__{h}{ext2}"
            
        rel = Path(netloc) / parent_path / filename
        
    return Path(os.path.normpath(rel))


def find_css_urls(css_text: str, css_url: str, base_netloc: str) -> Set[str]:
    urls: Set[str] = set()
    pattern = re.compile(r"url\(([^)]+)\)", re.IGNORECASE)
    for match in pattern.finditer(css_text or ""):
        raw = match.group(1).strip().strip('"\'')
        if raw.startswith(("data:", "mailto:")):
            continue
        normalized = normalize_url(css_url, raw, base_netloc, allow_external=True)
        if normalized:
            urls.add(normalized)
    return urls


def extract_links(soup: BeautifulSoup, page_url: str, base_netloc: str, domain_scope: str = "host") -> Tuple[Set[str], Set[str]]:
    html_links: Set[str] = set()
    asset_links: Set[str] = set()

    def _handle(raw: str, target: Set[str], allow_external: bool = False):
        normalized = normalize_url(page_url, raw, base_netloc, allow_external=allow_external, domain_scope=domain_scope)
        if normalized:
            target.add(normalized)

    for tag, attr, target, allow_ext in [
        ("a", "href", html_links, False),
        ("link", "href", asset_links, True),
        ("script", "src", asset_links, True),
        ("img", "src", asset_links, True),
        ("source", "src", asset_links, True),
        ("video", "src", asset_links, True),
        ("audio", "src", asset_links, True),
        ("iframe", "src", html_links, False),
        ("object", "data", asset_links, True),
        ("embed", "src", asset_links, True),
    ]:
        for el in soup.find_all(tag):
            val = el.get(attr)
            if val:
                _handle(val, target, allow_ext)

    srcset_attrs = ["srcset", "data-srcset"]
    for el in soup.find_all(["img", "source"]):
        for attr in srcset_attrs:
            srcset = el.get(attr)
            if not srcset:
                continue
            for part in [p.strip() for p in srcset.split(",") if p.strip()]:
                _handle(part.split()[0], asset_links, True)

    for el in soup.find_all(True):
        for attr in [
            "data-src",
            "data-lazy",
            "data-original",
            "data-bg",
            "data-background",
            "data-thumb",
            "data-image",
            "poster",
            "background",
        ]:
            val = el.get(attr)
            if val:
                _handle(val, asset_links, True)
        style = el.get("style")
        if style:
            asset_links.update(find_css_urls(style, page_url, base_netloc))
    for style in soup.find_all("style"):
        asset_links.update(find_css_urls(style.get_text(), page_url, base_netloc))

    return html_links, asset_links


def rewrite_css_urls(css_text: str, css_url: str, url_map: AssetMap, output_dir: Path, rel_base: Path, base_netloc: str) -> Tuple[str, List[str]]:
    asset_urls: List[str] = []
    pattern = re.compile(r"url\(([^)]+)\)", re.IGNORECASE)

    def repl(match):
        raw = match.group(1).strip().strip('"\'')
        if raw.startswith(("data:", "mailto:")):
            return match.group(0)
        normalized = normalize_url(css_url, raw, base_netloc, allow_external=True)
        if not normalized:
            return match.group(0)
        if normalized not in url_map:
            url_map[normalized] = url_to_local_path(normalized, output_dir, is_html=False)
        asset_urls.append(normalized)
        rel = Path(os.path.relpath(output_dir / url_map[normalized], (output_dir / rel_base).parent))
        return f"url({rel.as_posix()})"

    return pattern.sub(repl, css_text), asset_urls


def rewrite_html_links(soup: BeautifulSoup, url_map: AssetMap, current_url: str, current_rel: Path, output_dir: Path, base_netloc: str, domain_scope: str = "host") -> None:
    def replace(el, attr, is_asset=False):
        val = el.get(attr)
        if not val:
            return
        normalized = normalize_url(current_url, val, base_netloc, allow_external=is_asset, domain_scope=domain_scope)
        if normalized and normalized in url_map:
            rel = Path(os.path.relpath(output_dir / url_map[normalized], (output_dir / current_rel).parent))
            el[attr] = rel.as_posix()
        else:
            parsed_val = urlparse(val)
            if not parsed_val.scheme:
                el[attr] = urljoin(current_url, val)

    for tag, attr, asset in [
        ("a", "href", False),
        ("link", "href", True),
        ("script", "src", True),
        ("img", "src", True),
        ("source", "src", True),
        ("video", "src", True),
        ("audio", "src", True),
        ("iframe", "src", False),
        ("object", "data", True),
        ("embed", "src", True),
    ]:
        for el in soup.find_all(tag):
            replace(el, attr, asset)
    for el in soup.find_all(["img", "source"]):
        for attr in ["srcset", "data-srcset"]:
            srcset = el.get(attr)
            if not srcset:
                continue
            parts = []
            for part in [p.strip() for p in srcset.split(",") if p.strip()]:
                token = part.split()[0]
                normalized = normalize_url(current_url, token, base_netloc, allow_external=True)
                if normalized and normalized in url_map:
                    rel = Path(os.path.relpath(output_dir / url_map[normalized], (output_dir / current_rel).parent))
                    suffix = " ".join(part.split()[1:])
                    parts.append(" ".join(filter(None, [rel.as_posix(), suffix])))
                else:
                    parts.append(part)
            el[attr] = ", ".join(parts)
    for el in soup.find_all(style=True):
        text = el.get("style")
        if text:
            rewritten, _ = rewrite_css_urls(text, current_url, url_map, output_dir, current_rel, base_netloc)
            el["style"] = rewritten
    for style in soup.find_all("style"):
        text = style.string or style.get_text()
        if text:
            rewritten, _ = rewrite_css_urls(text, current_url, url_map, output_dir, current_rel, base_netloc)
            style.clear()
            style.append(rewritten)


def download_html_page_raw(
    session: requests.Session,
    url: str,
    output_dir: Path,
    rate_limiter: RateLimiter,
    url_map: AssetMap,
    base_netloc: str,
    rp: Optional[robotparser.RobotFileParser],
    args: argparse.Namespace,
    control: CrawlControl,
    add_bytes,
    progress_cb,
    lock: threading.RLock,
    driver=None,
) -> Tuple[List[str], List[str], bool]:
    if control.is_stopped():
        return [], [], False
    control.wait_if_paused()
    
    # Respect robots before fetching
    if not is_allowed_by_robots(url, rp, args.respect_robots, args.user_agent):
        logging.debug("Blocked by robots: %s", url)
        return [], [], False
        
    rate_limiter.wait()
    content = None
    
    if driver:
        try:
            driver.get(url)
            cookies = getattr(args, "cookies", None) or {}
            if cookies:
                # Add cookies and reload page
                for name, value in cookies.items():
                    try:
                        driver.add_cookie({"name": name, "value": value})
                    except Exception:
                        pass
                driver.get(url)
            time.sleep(2.0)
            content = driver.page_source.encode("utf-8")
        except Exception as exc:
            logging.warning("Selenium page fetch error %s: %s. Falling back to requests.", url, exc)
            content = None
            
    if content is None:
        try:
            headers = {"User-Agent": args.user_agent}
            custom_headers = getattr(args, "headers", None)
            if custom_headers:
                headers.update(custom_headers)
            cookies = getattr(args, "cookies", None) or {}
            
            resp = session.get(url, headers=headers, cookies=cookies, timeout=20)
        except Exception as exc:
            logging.warning("Page fetch error %s: %s", url, exc)
            return [], [], False
        if resp.status_code != 200:
            logging.warning("Failed page %s (%s)", url, resp.status_code)
            return [], [], False
        ctype = resp.headers.get("Content-Type", "").lower()
        if "text/html" not in ctype:
            logging.debug("Skipping non-HTML %s", url)
            return [], [], False
        content = resp.content

    soup = BeautifulSoup(content, "html.parser")
    links, assets = extract_links(soup, url, base_netloc, domain_scope=getattr(args, "domain_scope", "host"))
    
    with lock:
        current_rel = url_map.setdefault(url, url_to_local_path(url, output_dir, is_html=True))
    
    dest = output_dir / current_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    
    add_bytes(len(content))
    if progress_cb:
        progress_cb(message=f"Downloaded page: {url}", file_path=str(current_rel), file_size=f"{len(content)/1024:.1f} KB", status="HTML")
    return list(links), list(assets), True


def download_asset_raw(
    session: requests.Session,
    url: str,
    local_rel: Path,
    output_dir: Path,
    rate_limiter: RateLimiter,
    url_map: AssetMap,
    base_netloc: str,
    control: CrawlControl,
    add_bytes,
    progress_cb,
    lock: threading.RLock,
    asset_scheduled: Set[str],
    asset_executor: ThreadPoolExecutor,
    downloaded_assets: Set[str],
    args: argparse.Namespace,
) -> bool:
    if control.is_stopped():
        return False
    control.wait_if_paused()
    rate_limiter.wait()
    try:
        headers = {"User-Agent": args.user_agent}
        custom_headers = getattr(args, "headers", None)
        if custom_headers:
            headers.update(custom_headers)
        cookies = getattr(args, "cookies", None) or {}
        resp = session.get(url, headers=headers, cookies=cookies, timeout=20, allow_redirects=True)
    except Exception as exc:
        logging.warning("Asset fetch error %s: %s", url, exc)
        return False
    if resp.status_code != 200:
        logging.warning("Asset %s returned %s", url, resp.status_code)
        return False
    dest = output_dir / local_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    content = resp.content
    dest.write_bytes(content)
    
    with lock:
        downloaded_assets.add(url)
    
    ctype = resp.headers.get("Content-Type", "").split(";")[0].lower()
    if ctype == "text/css" or local_rel.suffix.lower() == ".css":
        try:
            text = resp.text if resp.encoding else resp.content.decode("utf-8", errors="ignore")
            extra = find_css_urls(text, url, base_netloc)
            for asset in extra:
                with lock:
                    if asset not in asset_scheduled:
                        asset_scheduled.add(asset)
                        if asset not in url_map:
                            url_map[asset] = url_to_local_path(asset, output_dir, is_html=False)
                        asset_executor.submit(
                            download_asset_raw,
                            session,
                            asset,
                            url_map[asset],
                            output_dir,
                            rate_limiter,
                            url_map,
                            base_netloc,
                            control,
                            add_bytes,
                            progress_cb,
                            lock,
                            asset_scheduled,
                            asset_executor,
                            downloaded_assets,
                            args,
                        )
        except Exception as e:
            logging.warning("Error parsing CSS URLs from %s: %s", url, e)
            
    add_bytes(len(content))
    if progress_cb:
        progress_cb(message=f"Downloaded asset: {url}", file_path=str(local_rel), file_size=f"{len(content)/1024:.1f} KB", status="ASSET")
    return True


def run_crawl_once(
    args: argparse.Namespace,
    output_dir: Path,
    control: CrawlControl,
    progress_cb,
    copy_index: int,
) -> bool:
    start_url = args.start_url
    if not start_url:
        return False
    if not start_url.startswith(("http://", "https://")):
        start_url = "https://" + start_url
    parsed = urlparse(start_url)
    base_netloc = parsed.netloc
    
    session = requests.Session()
    total_workers = args.html_workers + args.asset_workers
    adapter = requests.adapters.HTTPAdapter(pool_connections=total_workers, pool_maxsize=total_workers)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    
    rate_limiter = RateLimiter(args.delay)
    rp = load_robots(start_url, args.user_agent, args.respect_robots)
    
    lock = threading.RLock()
    url_map: AssetMap = {start_url: url_to_local_path(start_url, output_dir, is_html=True)}
    visited: Set[str] = set()
    scheduled: Set[str] = {start_url}
    asset_scheduled: Set[str] = set()
    downloaded_assets: Set[str] = set()
    
    html_queue = py_queue.Queue()
    html_queue.put((start_url, 0))
    
    html_executor = ThreadPoolExecutor(max_workers=args.html_workers)
    asset_executor = ThreadPoolExecutor(max_workers=args.asset_workers)
    
    active_html_tasks = 0
    bytes_downloaded = 0
    start_ts = time.time()

    def add_bytes(count: int):
        nonlocal bytes_downloaded
        with lock:
            bytes_downloaded += count
            current_bytes = bytes_downloaded
            current_visited_len = len(visited)
        if progress_cb:
            elapsed = max(time.time() - start_ts, 0.001)
            progress_cb(
                message=None,
                bytes_downloaded=current_bytes,
                mb_downloaded=current_bytes / (1024 * 1024),
                mb_per_sec=(current_bytes / (1024 * 1024)) / elapsed,
                pages=current_visited_len,
            )

    def html_worker_loop():
        nonlocal active_html_tasks
        driver = None
        if getattr(args, "render_js", False):
            try:
                from selenium import webdriver
                from selenium.webdriver.chrome.options import Options
                options = Options()
                options.add_argument("--headless")
                options.add_argument("--disable-gpu")
                options.add_argument("--no-sandbox")
                options.add_argument(f"user-agent={args.user_agent}")
                driver = webdriver.Chrome(options=options)
                driver.set_page_load_timeout(30)
            except Exception as e:
                logging.warning(f"Failed to start Selenium WebDriver: {e}. Falling back to standard requests.")

        try:
            while not control.is_stopped():
                with lock:
                    if args.max_pages > 0 and len(visited) >= args.max_pages:
                        break
                
                try:
                    url, depth = html_queue.get(timeout=0.1)
                except py_queue.Empty:
                    with lock:
                        if active_html_tasks == 0:
                            break
                    continue
                    
                with lock:
                    active_html_tasks += 1
                    
                try:
                    html_links, asset_links, ok = download_html_page_raw(
                        session,
                        url,
                        output_dir,
                        rate_limiter,
                        url_map,
                        base_netloc,
                        rp,
                        args,
                        control,
                        add_bytes,
                        progress_cb,
                        lock,
                        driver=driver,
                    )
                    if ok:
                        with lock:
                            visited.add(url)
                            
                        for link in html_links:
                            with lock:
                                if (link not in scheduled and 
                                    (args.max_pages == 0 or len(scheduled) < args.max_pages) and 
                                    depth + 1 <= args.max_depth):
                                    scheduled.add(link)
                                    url_map[link] = url_to_local_path(link, output_dir, is_html=True)
                                    html_queue.put((link, depth + 1))
                                    
                        for asset in asset_links:
                            with lock:
                                if asset not in asset_scheduled:
                                    asset_scheduled.add(asset)
                                    if asset not in url_map:
                                        url_map[asset] = url_to_local_path(asset, output_dir, is_html=False)
                                    asset_executor.submit(
                                        download_asset_raw,
                                        session,
                                        asset,
                                        url_map[asset],
                                        output_dir,
                                        rate_limiter,
                                        url_map,
                                        base_netloc,
                                        control,
                                        add_bytes,
                                        progress_cb,
                                        lock,
                                        asset_scheduled,
                                        asset_executor,
                                        downloaded_assets,
                                        args,
                                    )
                except Exception as e:
                    logging.error("Worker error crawling %s: %s", url, e)
                finally:
                    with lock:
                        active_html_tasks -= 1
                    html_queue.task_done()
        finally:
            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

    html_futures = []
    for _ in range(args.html_workers):
        html_futures.append(html_executor.submit(html_worker_loop))
        
    wait(html_futures)
    html_executor.shutdown(wait=True)
    
    asset_executor.shutdown(wait=True)
    
    if not control.is_stopped():
        if progress_cb:
            progress_cb(message="Starting post-crawl link rewriting (Pass 2)...")
        
        with lock:
            downloaded = visited.union(downloaded_assets)
            visited_snapshot = list(visited)
            assets_snapshot = list(downloaded_assets)
            url_map_snapshot = dict(url_map)
            
        for url in visited_snapshot:
            if url in url_map_snapshot:
                file_rel = url_map_snapshot[url]
                file_path = output_dir / file_rel
                post_process_html(file_path, url, url_map_snapshot, downloaded, output_dir, base_netloc, domain_scope=getattr(args, "domain_scope", "host"))
                
        for url in assets_snapshot:
            if url in url_map_snapshot:
                file_rel = url_map_snapshot[url]
                if file_rel.suffix.lower() == ".css":
                    file_path = output_dir / file_rel
                    post_process_css_file(file_path, url, url_map_snapshot, downloaded, output_dir, base_netloc)
                    
        if progress_cb:
            progress_cb(message="Post-crawl link rewriting completed successfully!")
            
    return not control.is_stopped()


def run_crawl(args: argparse.Namespace, progress_cb=None, control: Optional[CrawlControl] = None) -> None:
    if not args.start_url:
        logging.error("start_url is required")
        if getattr(args, "gui", False):
            raise ValueError("start_url is required")
        else:
            sys.exit(1)
            
    if getattr(args, "complete_clone", False):
        args.max_depth = 99
        args.max_pages = 0

    if control is None:
        control = CrawlControl()
    copies = max(1, args.copies)
    base_output = resolve_output_dir(args.output_dir)
    while not control.is_stopped():
        for idx in range(1, copies + 1):
            if control.is_stopped():
                break
            folder = base_output if copies == 1 else base_output / str(idx)
            folder.mkdir(parents=True, exist_ok=True)
            success = run_crawl_once(args, folder, control, progress_cb, idx)
            if not success:
                control.stop()
                break
            if args.loop and not control.is_stopped():
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(parents=True, exist_ok=True)
        if not args.loop:
            break


def load_settings() -> dict:
    settings = {
        "appearance_mode": "dark",
        "color_theme": "blue",
        "minimize_to_tray": True,
        "default_output_dir": str(DEFAULT_OUTPUT_DIR)
    }
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, "r") as f:
                loaded = json.load(f)
                settings.update(loaded)
        except Exception:
            pass
    out_dir = settings.get("default_output_dir", "")
    if out_dir:
        settings["default_output_dir"] = str(from_portable_path(out_dir))
    return settings


def save_settings(settings: dict):
    try:
        save_copy = dict(settings)
        out_dir = save_copy.get("default_output_dir", "")
        if out_dir:
            save_copy["default_output_dir"] = to_portable_path(out_dir)
        with open(SETTINGS_FILE, "w") as f:
            json.dump(save_copy, f, indent=4)
    except Exception as e:
        logging.error(f"Failed to save settings: {e}")



def parse_interval(val_str: str) -> float:
    val_str = val_str.lower().strip()
    match = re.search(r"([\d\.]+)\s*(min|hour|hr|h|day|d)?", val_str)
    if not match:
        return 10.0
    val = float(match.group(1))
    unit = match.group(2)
    if unit in ("hour", "hr", "h"):
        val *= 60
    elif unit in ("day", "d"):
        val *= 1440
    return max(0.1, val)


if GUI_AVAILABLE:
    class ScrollableMonitorList(customtkinter.CTkScrollableFrame):
        def __init__(self, master, **kwargs):
            super().__init__(master, **kwargs)
            self.cards = {}

        def update_list(self, monitors: list, on_delete, on_toggle, on_check):
            for widget in self.winfo_children():
                widget.destroy()
            self.cards.clear()

            if not monitors:
                lbl = customtkinter.CTkLabel(self, text="No websites monitored. Add one on the left!", font=("Segoe UI", 13, "italic"))
                lbl.pack(pady=40)
                return

            for m in monitors:
                card = customtkinter.CTkFrame(self, fg_color="#1e1e24" if customtkinter.get_appearance_mode() == "Dark" else "#f0f0f5", corner_radius=8)
                card.pack(fill="x", pady=6, padx=4)
                
                # Header Row: Name & Status Badge
                header = customtkinter.CTkFrame(card, fg_color="transparent")
                header.pack(fill="x", padx=10, pady=(8, 2))
                
                name_lbl = customtkinter.CTkLabel(header, text=m.name, font=("Segoe UI", 14, "bold"))
                name_lbl.pack(side="left")
                
                # Status configuration
                status_texts = {
                    "never": "● Pending",
                    "no_change": "● Checked",
                    "changed": "● Changed",
                    "error": "● Error"
                }
                status_colors = {
                    "never": "gray",
                    "no_change": "#2eb82e",
                    "changed": "#FFB84C",
                    "error": "#FF6B6B"
                }
                
                status_lbl = customtkinter.CTkLabel(
                    header, 
                    text=status_texts.get(m.last_status, "● Unknown"),
                    text_color=status_colors.get(m.last_status, "gray"),
                    font=("Segoe UI", 12, "bold")
                )
                status_lbl.pack(side="right")

                # URL Row
                url_lbl = customtkinter.CTkLabel(card, text=m.url, font=("Segoe UI", 11), text_color="gray", anchor="w")
                url_lbl.pack(fill="x", padx=10, pady=2)
                
                # Meta info (Interval & Type & Last checked & Size & Latency)
                last_check_str = time.strftime('%H:%M:%S', time.localtime(m.last_checked)) if m.last_checked > 0 else "Never"
                size_str = f"{m.size / 1024:.2f} KB" if m.size > 0 else "N/A"
                latency_str = f"{m.latency} ms" if m.latency > 0 else "N/A"
                
                deep_text = ""
                if getattr(m, "deep_checking", False):
                    deep_results = getattr(m, "deep_check_results", {}) or {}
                    total = deep_results.get("total_checked", 0)
                    broken = deep_results.get("broken_count", 0)
                    if total > 0:
                        deep_text = f" | Deep Check: {broken}/{total} Broken"
                    else:
                        deep_text = " | Deep Check: Pending"
                        
                meta_text = f"Type: {m.monitor_type.replace('_', ' ').title()} | Interval: {m.interval}m | Last Check: {last_check_str}\nSize: {size_str} | Latency: {latency_str}{deep_text}"
                
                meta_lbl = customtkinter.CTkLabel(card, text=meta_text, font=("Segoe UI", 11), text_color="gray70", anchor="w", justify="left")
                meta_lbl.pack(fill="x", padx=10, pady=2)
                


                # Controls Row
                controls = customtkinter.CTkFrame(card, fg_color="transparent")
                controls.pack(fill="x", padx=10, pady=(4, 8))
                
                # Pause/Resume Switch
                switch_var = customtkinter.BooleanVar(value=m.active)
                # Keep reference to avoid garbage collection issues in lambda
                mid = m.id
                
                switch = customtkinter.CTkSwitch(
                    controls, 
                    text="Active", 
                    variable=switch_var,
                    font=("Segoe UI", 11),
                    command=lambda mid=mid, var=switch_var: on_toggle(mid, var.get())
                )
                switch.pack(side="left", padx=(0, 10))
                
                # Delete Button (Red)
                del_btn = customtkinter.CTkButton(
                    controls,
                    text="Delete",
                    width=60,
                    height=24,
                    fg_color="#CC3636",
                    hover_color="#A82828",
                    font=("Segoe UI", 11, "bold"),
                    command=lambda mid=mid: on_delete(mid)
                )
                del_btn.pack(side="right", padx=2)
                
                # Check Now Button (Blue)
                check_btn = customtkinter.CTkButton(
                    controls,
                    text="Check Now",
                    width=80,
                    height=24,
                    font=("Segoe UI", 11),
                    command=lambda mid=mid: on_check(mid)
                )
                check_btn.pack(side="right", padx=4)


    class CrawlerFrame(customtkinter.CTkFrame):
        def __init__(self, master, start_callback, stop_callback, pause_callback, preview_callback, zip_callback, settings, **kwargs):
            super().__init__(master, **kwargs)
            self.start_callback = start_callback
            self.stop_callback = stop_callback
            self.pause_callback = pause_callback
            self.preview_callback = preview_callback
            self.zip_callback = zip_callback
            
            # Title
            title = customtkinter.CTkLabel(self, text="🕸️ Web Crawler Dashboard", font=("Segoe UI", 20, "bold"))
            title.pack(anchor="w", padx=20, pady=(15, 10))
            
            # Form Container
            form = customtkinter.CTkFrame(self)
            form.pack(fill="x", padx=20, pady=10)
            
            customtkinter.CTkLabel(form, text="Start URL:", font=("Segoe UI", 13, "bold")).grid(row=0, column=0, sticky="w", padx=10, pady=6)
            self.url_var = customtkinter.StringVar(value="https://example.com")
            self.url_entry = customtkinter.CTkEntry(form, textvariable=self.url_var, placeholder_text="https://example.com")
            self.url_entry.grid(row=0, column=1, columnspan=2, sticky="we", padx=10, pady=6)
            
            customtkinter.CTkLabel(form, text="Output Folder:", font=("Segoe UI", 13, "bold")).grid(row=1, column=0, sticky="w", padx=10, pady=6)
            self.out_var = customtkinter.StringVar(value=settings.get("default_output_dir", ""))
            self.out_entry = customtkinter.CTkEntry(form, textvariable=self.out_var, placeholder_text="Select output folder")
            self.out_entry.grid(row=1, column=1, sticky="we", padx=10, pady=6)
            
            browse_btn = customtkinter.CTkButton(form, text="Browse...", width=80, command=self.browse_folder)
            browse_btn.grid(row=1, column=2, sticky="e", padx=10, pady=6)
            
            form.columnconfigure(1, weight=1)

            # Advanced Settings Grid
            adv_frame = customtkinter.CTkFrame(self)
            adv_frame.pack(fill="x", padx=20, pady=5)
            
            # Label
            adv_title = customtkinter.CTkLabel(adv_frame, text="Advanced Crawl Configuration", font=("Segoe UI", 12, "bold"))
            adv_title.grid(row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(5, 5))
            
            def grid_entry(label, default, r, c):
                customtkinter.CTkLabel(adv_frame, text=label, font=("Segoe UI", 11)).grid(row=r, column=c, sticky="w", padx=10, pady=2)
                var = customtkinter.StringVar(value=default)
                entry = customtkinter.CTkEntry(adv_frame, textvariable=var, width=70, height=22)
                entry.grid(row=r, column=c+1, sticky="w", padx=10, pady=2)
                return var
                
            self.page_var = grid_entry("Max Pages (0=∞):", "0", 1, 0)
            self.depth_var = grid_entry("Max Depth:", "5", 1, 2)
            self.delay_var = grid_entry("Delay (s):", "0.5", 2, 0)
            self.copies_var = grid_entry("Copies:", "1", 2, 2)
            self.html_workers_var = grid_entry("HTML Workers:", "4", 3, 0)
            self.asset_workers_var = grid_entry("Asset Workers:", "12", 3, 2)
            
            # Switches
            self.respect_var = customtkinter.BooleanVar(value=True)
            self.respect_switch = customtkinter.CTkSwitch(adv_frame, text="Respect robots.txt", variable=self.respect_var, font=("Segoe UI", 11))
            self.respect_switch.grid(row=4, column=0, columnspan=2, sticky="w", padx=10, pady=6)
            
            self.loop_var = customtkinter.BooleanVar(value=False)
            self.loop_switch = customtkinter.CTkSwitch(adv_frame, text="Loop copies when finished", variable=self.loop_var, font=("Segoe UI", 11))
            self.loop_switch.grid(row=4, column=2, columnspan=2, sticky="w", padx=10, pady=6)

            # Domain Scope, JS Render, and Complete Cloning controls
            customtkinter.CTkLabel(adv_frame, text="Domain Scope:", font=("Segoe UI", 11)).grid(row=5, column=0, sticky="w", padx=10, pady=2)
            self.domain_scope_var = customtkinter.StringVar(value="Current Host Only")
            self.domain_scope_combo = customtkinter.CTkComboBox(
                adv_frame,
                values=["Current Host Only", "Include Subdomains", "Parent Domain & Subdomains", "Allow Any Domain"],
                variable=self.domain_scope_var,
                width=180,
                height=22,
                font=("Segoe UI", 11),
                command=self.on_domain_scope_change
            )
            self.domain_scope_combo.grid(row=5, column=1, sticky="w", padx=10, pady=2)

            self.domain_scope_desc = customtkinter.CTkLabel(
                adv_frame,
                text="Crawl only pages on the exact host of the start URL.",
                font=("Segoe UI", 10, "italic"),
                text_color="gray70"
            )
            self.domain_scope_desc.grid(row=6, column=0, columnspan=2, sticky="w", padx=10, pady=(0, 4))

            self.render_js_var = customtkinter.BooleanVar(value=False)
            self.render_js_switch = customtkinter.CTkSwitch(
                adv_frame,
                text="Render JavaScript (Dynamic)",
                variable=self.render_js_var,
                font=("Segoe UI", 11)
            )
            self.render_js_switch.grid(row=5, column=2, columnspan=2, sticky="w", padx=10, pady=2)

            self.complete_clone_var = customtkinter.BooleanVar(value=False)
            self.complete_clone_switch = customtkinter.CTkSwitch(
                adv_frame,
                text="Complete Website Mirroring",
                variable=self.complete_clone_var,
                font=("Segoe UI", 11)
            )
            self.complete_clone_switch.grid(row=6, column=2, columnspan=2, sticky="w", padx=10, pady=2)

            # Custom Headers and Cookies Inputs
            customtkinter.CTkLabel(adv_frame, text="Custom Headers:", font=("Segoe UI", 11)).grid(row=7, column=0, sticky="w", padx=10, pady=2)
            self.headers_var = customtkinter.StringVar(value="")
            self.headers_entry = customtkinter.CTkEntry(adv_frame, textvariable=self.headers_var, placeholder_text="e.g. Authorization: Bearer token, X-My-Header: value", height=22)
            self.headers_entry.grid(row=7, column=1, columnspan=3, sticky="we", padx=10, pady=2)
            
            customtkinter.CTkLabel(adv_frame, text="Custom Cookies:", font=("Segoe UI", 11)).grid(row=8, column=0, sticky="w", padx=10, pady=2)
            self.cookies_var = customtkinter.StringVar(value="")
            self.cookies_entry = customtkinter.CTkEntry(adv_frame, textvariable=self.cookies_var, placeholder_text="e.g. sessionid=12345; cookie_name=value", height=22)
            self.cookies_entry.grid(row=8, column=1, columnspan=3, sticky="we", padx=10, pady=2)

            # Controls Panel
            ctrl_frame = customtkinter.CTkFrame(self, fg_color="transparent")
            ctrl_frame.pack(fill="x", padx=20, pady=10)
            
            self.start_btn = customtkinter.CTkButton(ctrl_frame, text="Start Crawl", fg_color="#2eb82e", hover_color="#248f24", font=("Segoe UI", 13, "bold"), command=self.start_callback)
            self.start_btn.pack(side="left", padx=5)
            
            self.pause_btn = customtkinter.CTkButton(ctrl_frame, text="Pause", fg_color="#FFB84C", hover_color="#E09F3E", font=("Segoe UI", 13, "bold"), command=self.pause_callback, state="disabled")
            self.pause_btn.pack(side="left", padx=5)
            
            self.stop_btn = customtkinter.CTkButton(ctrl_frame, text="Stop", fg_color="#CC3636", hover_color="#A82828", font=("Segoe UI", 13, "bold"), command=self.stop_callback, state="disabled")
            self.stop_btn.pack(side="left", padx=5)

            self.preview_btn = customtkinter.CTkButton(ctrl_frame, text="Preview Offline", fg_color="#00A8CC", hover_color="#008CA8", font=("Segoe UI", 13, "bold"), command=self.preview_callback)
            self.preview_btn.pack(side="right", padx=5)
            
            self.zip_btn = customtkinter.CTkButton(ctrl_frame, text="Export to ZIP", fg_color="#7000FF", hover_color="#5700C7", font=("Segoe UI", 13, "bold"), command=self.zip_callback)
            self.zip_btn.pack(side="right", padx=5)

            # Metrics
            metrics_frame = customtkinter.CTkFrame(self)
            metrics_frame.pack(fill="x", padx=20, pady=5)
            
            self.progress_bar = customtkinter.CTkProgressBar(metrics_frame)
            self.progress_bar.set(0)
            self.progress_bar.pack(fill="x", padx=10, pady=(8, 2))
            
            stats_box = customtkinter.CTkFrame(metrics_frame, fg_color="transparent")
            stats_box.pack(fill="x", padx=10, pady=(2, 8))
            
            customtkinter.CTkLabel(stats_box, text="Pages: ", font=("Segoe UI", 11, "bold")).pack(side="left")
            self.stats_pages = customtkinter.CTkLabel(stats_box, text="0 / -", font=("Segoe UI", 11))
            self.stats_pages.pack(side="left", padx=(0, 20))
            
            customtkinter.CTkLabel(stats_box, text="Downloaded: ", font=("Segoe UI", 11, "bold")).pack(side="left")
            self.stats_data = customtkinter.CTkLabel(stats_box, text="0.00 MB", font=("Segoe UI", 11))
            self.stats_data.pack(side="left", padx=(0, 20))
            
            customtkinter.CTkLabel(stats_box, text="Speed: ", font=("Segoe UI", 11, "bold")).pack(side="left")
            self.stats_speed = customtkinter.CTkLabel(stats_box, text="0.00 MB/s", font=("Segoe UI", 11))
            self.stats_speed.pack(side="left", padx=(0, 20))
            
            self.stats_status = customtkinter.CTkLabel(stats_box, text="Status: Idle", font=("Segoe UI", 11, "bold"), text_color="gray")
            self.stats_status.pack(side="right")

            # Tabview for Log Console and Downloaded Files
            self.tabview = customtkinter.CTkTabview(self)
            self.tabview.pack(fill="both", expand=True, padx=20, pady=(2, 15))
            
            self.tab_console = self.tabview.add("Real-time Console")
            self.tab_files = self.tabview.add("Downloaded Files")
            
            # Log Box in console tab
            self.log_box = customtkinter.CTkTextbox(self.tab_console, font=("Consolas", 11), fg_color="#0D0E15", text_color="#00FF66")
            self.log_box.pack(fill="both", expand=True)
            self.log_box.configure(state="disabled")
            
            # Textbox in downloaded files tab
            self.files_box = customtkinter.CTkTextbox(self.tab_files, font=("Consolas", 11), fg_color="#0D0E15", text_color="#00F0FF")
            self.files_box.pack(fill="both", expand=True)
            self.files_box.configure(state="disabled")

        def on_domain_scope_change(self, choice):
            descriptions = {
                "Current Host Only": "Crawl only pages on the exact host of the start URL.",
                "Include Subdomains": "Crawl host and any of its subdomains (e.g. sub.example.com).",
                "Parent Domain & Subdomains": "Crawl the root domain and all its subdomains, even if starting on a subdomain.",
                "Allow Any Domain": "Unrestricted crawling (crawls external links up to depth limit)."
            }
            self.domain_scope_desc.configure(text=descriptions.get(choice, ""))

        def browse_folder(self):
            folder = customtkinter.filedialog.askdirectory()
            if folder:
                self.out_var.set(folder)

        def append_log(self, text):
            self.log_box.configure(state="normal")
            self.log_box.insert("end", text + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        def clear_logs(self):
            self.log_box.configure(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.configure(state="disabled")
            
        def append_file_log(self, file_path, file_size, status):
            self.files_box.configure(state="normal")
            self.files_box.insert("end", f"[{status}] {file_path} ({file_size})\n")
            self.files_box.see("end")
            self.files_box.configure(state="disabled")
            
        def clear_files_log(self):
            self.files_box.configure(state="normal")
            self.files_box.delete("1.0", "end")
            self.files_box.configure(state="disabled")


    class MonitorFrame(customtkinter.CTkFrame):
        def __init__(self, master, monitor_engine: MonitorEngine, **kwargs):
            super().__init__(master, **kwargs)
            self.monitor_engine = monitor_engine
            
            # Title
            title = customtkinter.CTkLabel(self, text="👁️ Website Change Monitor", font=("Segoe UI", 20, "bold"))
            title.pack(anchor="w", padx=20, pady=(15, 10))

            # Split layout: Form (left), List (right)
            split = customtkinter.CTkFrame(self, fg_color="transparent")
            split.pack(fill="both", expand=True, padx=20, pady=(5, 15))
            
            # Left Card: Add Monitor
            form_card = customtkinter.CTkFrame(split, width=280)
            form_card.pack(side="left", fill="both", padx=(0, 10))
            
            customtkinter.CTkLabel(form_card, text="Add New Monitor", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=15, pady=(15, 10))
            
            def add_field(label, placeholder):
                customtkinter.CTkLabel(form_card, text=label, font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=15, pady=(4, 1))
                entry = customtkinter.CTkEntry(form_card, placeholder_text=placeholder)
                entry.pack(fill="x", padx=15, pady=2)
                return entry
                
            self.mon_name = add_field("Site Name:", "My Blog")
            self.mon_url = add_field("Target URL:", "https://blog.com")
            
            customtkinter.CTkLabel(form_card, text="Check Interval:", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=15, pady=(4, 1))
            self.mon_interval = customtkinter.CTkComboBox(form_card, values=["1 min", "5 min", "10 min", "30 min", "1 hour", "4 hours", "12 hours", "24 hours"])
            self.mon_interval.set("10 min")
            self.mon_interval.pack(fill="x", padx=15, pady=2)
            
            customtkinter.CTkLabel(form_card, text="Monitor Type:", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=15, pady=(4, 1))
            self.mon_type = customtkinter.CTkComboBox(form_card, values=["Whole Page (Hash)", "CSS Selector", "Text Presence"], command=self.on_type_change)
            self.mon_type.set("Whole Page (Hash)")
            self.mon_type.pack(fill="x", padx=15, pady=2)
            
            # Dynamic fields
            customtkinter.CTkLabel(form_card, text="CSS Selector:", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=15, pady=(4, 1))
            self.mon_selector = customtkinter.CTkEntry(form_card, placeholder_text="e.g. #booking-table", state="disabled")
            self.mon_selector.pack(fill="x", padx=15, pady=2)
            
            customtkinter.CTkLabel(form_card, text="Target Alert Text:", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=15, pady=(4, 1))
            self.mon_text = customtkinter.CTkEntry(form_card, placeholder_text="e.g. Open Slots Available", state="disabled")
            self.mon_text.pack(fill="x", padx=15, pady=2)

            self.mon_headers = add_field("Custom Headers (Optional):", "e.g. X-Header: val, Auth: bearer")
            self.mon_cookies = add_field("Custom Cookies (Optional):", "e.g. name=val; name2=val2")
            
            # Deep Check controls
            self.mon_deep_var = customtkinter.BooleanVar(value=False)
            self.mon_deep_switch = customtkinter.CTkSwitch(
                form_card,
                text="Deep Link Outage Checking",
                variable=self.mon_deep_var,
                font=("Segoe UI", 11)
            )
            self.mon_deep_switch.pack(anchor="w", padx=15, pady=6)
            
            # Add Button
            add_btn = customtkinter.CTkButton(
                form_card, 
                text="Start Monitoring", 
                fg_color="#00A8CC", 
                hover_color="#008CA8", 
                font=("Segoe UI", 13, "bold"),
                command=self.add_monitor
            )
            add_btn.pack(fill="x", padx=15, pady=(15, 0))

            # Right Card: Monitors List
            list_card = customtkinter.CTkFrame(split)
            list_card.pack(side="right", fill="both", expand=True)
            
            customtkinter.CTkLabel(list_card, text="Monitored Websites", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=15, pady=(15, 5))
            
            self.monitor_list = ScrollableMonitorList(list_card, label_text="Monitors config file")
            self.monitor_list.pack(fill="both", expand=True, padx=15, pady=(0, 15))

        def on_type_change(self, choice):
            if choice == "CSS Selector":
                self.mon_selector.configure(state="normal")
                self.mon_text.configure(state="disabled")
            elif choice == "Text Presence":
                self.mon_selector.configure(state="disabled")
                self.mon_text.configure(state="normal")
            else:
                self.mon_selector.configure(state="disabled")
                self.mon_text.configure(state="disabled")

        def add_monitor(self):
            name = self.mon_name.get().strip()
            url = self.mon_url.get().strip()
            interval_str = self.mon_interval.get().strip()
            m_type_friendly = self.mon_type.get()
            
            if not name or not url:
                customtkinter.messagebox.showerror("Error", "Name and URL are required.")
                return
                
            interval = parse_interval(interval_str)
            
            # Map type friendly names to DB format
            type_map = {
                "Whole Page (Hash)": "hash",
                "CSS Selector": "selector",
                "Text Presence": "text_presence"
            }
            m_type = type_map[m_type_friendly]
            
            selector = self.mon_selector.get().strip() if m_type == "selector" else None
            text = self.mon_text.get().strip() if m_type == "text_presence" else None
            
            if m_type == "selector" and not selector:
                customtkinter.messagebox.showerror("Error", "CSS Selector is required for selector type.")
                return
            if m_type == "text_presence" and not text:
                customtkinter.messagebox.showerror("Error", "Target Alert Text is required for text presence type.")
                return
                
            headers_dict = parse_headers_str(self.mon_headers.get().strip())
            cookies_dict = parse_cookies_str(self.mon_cookies.get().strip())

            self.monitor_engine.add_monitor(
                name=name,
                url=url,
                interval=interval,
                monitor_type=m_type,
                selector=selector,
                target_text=text,
                headers=headers_dict,
                cookies=cookies_dict,
                deep_checking=self.mon_deep_var.get(),
                deep_check_depth=1
            )
            
            # Clear form
            self.mon_name.delete(0, "end")
            self.mon_url.delete(0, "end")
            self.mon_selector.delete(0, "end")
            self.mon_text.delete(0, "end")
            self.mon_headers.delete(0, "end")
            self.mon_cookies.delete(0, "end")
            self.mon_deep_var.set(False)
            
        def refresh_list(self):
            # Safe call because monitor list is loaded in background thread
            monitors = list(self.monitor_engine.monitors.values())
            self.monitor_list.update_list(
                monitors, 
                on_delete=self.monitor_engine.delete_monitor,
                on_toggle=self.monitor_engine.toggle_monitor,
                on_check=self.run_manual_check
            )
            
        def run_manual_check(self, monitor_id):
            # Run check in a background thread to prevent GUI lockup
            threading.Thread(
                target=self.monitor_engine.check_monitor,
                args=(monitor_id,),
                daemon=True
            ).start()


    class SettingsFrame(customtkinter.CTkScrollableFrame):
        def __init__(self, master, settings, on_change_settings, **kwargs):
            super().__init__(master, **kwargs)
            self.settings = settings
            self.on_change_settings = on_change_settings
            
            # Title
            title = customtkinter.CTkLabel(self, text="⚙️ Application Settings", font=("Segoe UI", 20, "bold"))
            title.pack(anchor="w", padx=20, pady=(15, 10))
            
            # Card 1: Visual Theme
            visual = customtkinter.CTkFrame(self)
            visual.pack(fill="x", padx=20, pady=10)
            
            customtkinter.CTkLabel(visual, text="Visual Customization", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=15, pady=(15, 5))
            
            # Subframe for theme row
            row1 = customtkinter.CTkFrame(visual, fg_color="transparent")
            row1.pack(fill="x", padx=15, pady=5)
            
            customtkinter.CTkLabel(row1, text="Appearance Mode:", font=("Segoe UI", 12)).pack(side="left")
            self.theme_opt = customtkinter.CTkComboBox(row1, values=["System", "Dark", "Light"], command=self.update_theme)
            self.theme_opt.set(settings.get("appearance_mode", "Dark").capitalize())
            self.theme_opt.pack(side="left", padx=20)
            
            # Card 2: Behavior
            behavior = customtkinter.CTkFrame(self)
            behavior.pack(fill="x", padx=20, pady=10)
            
            customtkinter.CTkLabel(behavior, text="System Behavior", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=15, pady=(15, 5))
            
            self.tray_var = customtkinter.BooleanVar(value=settings.get("minimize_to_tray", True))
            self.tray_switch = customtkinter.CTkSwitch(
                behavior, 
                text="Minimize to Windows System Tray on close", 
                variable=self.tray_var, 
                font=("Segoe UI", 12),
                command=self.update_behavior
            )
            self.tray_switch.pack(anchor="w", padx=15, pady=10)

            # Card 3: Notification Configuration
            noti_card = customtkinter.CTkFrame(self)
            noti_card.pack(fill="x", padx=20, pady=10)
            
            customtkinter.CTkLabel(noti_card, text="Notification Alert Settings", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=15, pady=(15, 5))
            
            # Load current notification settings
            self.noti_config = self.settings.get("notifications", {})
            self.windows_enabled_var = customtkinter.BooleanVar(value=self.noti_config.get("windows_enabled", True))
            self.email_enabled_var = customtkinter.BooleanVar(value=self.noti_config.get("email_enabled", False))
            self.email_smtp_server_var = customtkinter.StringVar(value=self.noti_config.get("email_smtp_server", ""))
            self.email_smtp_port_var = customtkinter.StringVar(value=str(self.noti_config.get("email_smtp_port", 587)))
            self.email_username_var = customtkinter.StringVar(value=self.noti_config.get("email_username", ""))
            self.email_password_var = customtkinter.StringVar(value=self.noti_config.get("email_password", ""))
            self.email_sender_var = customtkinter.StringVar(value=self.noti_config.get("email_sender", ""))
            self.email_recipient_var = customtkinter.StringVar(value=self.noti_config.get("email_recipient", ""))
            
            self.telegram_enabled_var = customtkinter.BooleanVar(value=self.noti_config.get("telegram_enabled", False))
            self.telegram_bot_token_var = customtkinter.StringVar(value=self.noti_config.get("telegram_bot_token", ""))
            self.telegram_chat_id_var = customtkinter.StringVar(value=self.noti_config.get("telegram_chat_id", ""))

            # Embed Tabview for Notification Channels
            self.noti_tab = customtkinter.CTkTabview(noti_card, height=280)
            self.noti_tab.pack(fill="x", padx=15, pady=10)
            
            self.tab_win = self.noti_tab.add("Windows Toast")
            self.tab_email = self.noti_tab.add("Email Alerts")
            self.tab_tg = self.noti_tab.add("Telegram Alerts")

            # Windows tab layout
            win_switch = customtkinter.CTkSwitch(
                self.tab_win, 
                text="Enable Windows Desktop Toast alerts on webpage changes/outages", 
                variable=self.windows_enabled_var, 
                font=("Segoe UI", 12)
            )
            win_switch.pack(anchor="w", padx=15, pady=15)

            # Email tab layout (Grid)
            email_top = customtkinter.CTkFrame(self.tab_email, fg_color="transparent")
            email_top.pack(fill="x", anchor="w", padx=10, pady=5)
            email_switch = customtkinter.CTkSwitch(
                email_top,
                text="Enable Email Notifications",
                variable=self.email_enabled_var,
                font=("Segoe UI", 12)
            )
            email_switch.pack(side="left")

            email_grid = customtkinter.CTkFrame(self.tab_email, fg_color="transparent")
            email_grid.pack(fill="x", padx=10, pady=5)
            
            def create_grid_input(parent, label_text, var, row, col, show=None):
                customtkinter.CTkLabel(parent, text=label_text, font=("Segoe UI", 11)).grid(row=row, column=col, sticky="w", padx=5, pady=2)
                ent = customtkinter.CTkEntry(parent, textvariable=var, height=22, font=("Segoe UI", 11))
                if show:
                    ent.configure(show=show)
                ent.grid(row=row, column=col+1, sticky="we", padx=5, pady=2)
                return ent

            create_grid_input(email_grid, "SMTP Server:", self.email_smtp_server_var, 0, 0)
            create_grid_input(email_grid, "SMTP Port:", self.email_smtp_port_var, 0, 2)
            create_grid_input(email_grid, "Sender Email:", self.email_sender_var, 1, 0)
            create_grid_input(email_grid, "Recipient Email:", self.email_recipient_var, 1, 2)
            create_grid_input(email_grid, "Username:", self.email_username_var, 2, 0)
            create_grid_input(email_grid, "Password:", self.email_password_var, 2, 2, show="*")
            
            email_grid.columnconfigure(1, weight=1)
            email_grid.columnconfigure(3, weight=1)

            # Telegram tab layout (Grid)
            tg_top = customtkinter.CTkFrame(self.tab_tg, fg_color="transparent")
            tg_top.pack(fill="x", anchor="w", padx=10, pady=5)
            tg_switch = customtkinter.CTkSwitch(
                tg_top,
                text="Enable Telegram Notifications",
                variable=self.telegram_enabled_var,
                font=("Segoe UI", 12)
            )
            tg_switch.pack(side="left")

            tg_grid = customtkinter.CTkFrame(self.tab_tg, fg_color="transparent")
            tg_grid.pack(fill="x", padx=10, pady=5)
            create_grid_input(tg_grid, "Bot Token:", self.telegram_bot_token_var, 0, 0)
            create_grid_input(tg_grid, "Chat ID:", self.telegram_chat_id_var, 1, 0)
            tg_grid.columnconfigure(1, weight=1)

            # Controls Panel
            noti_ctrls = customtkinter.CTkFrame(noti_card, fg_color="transparent")
            noti_ctrls.pack(fill="x", padx=15, pady=(0, 15))
            
            save_noti_btn = customtkinter.CTkButton(
                noti_ctrls, 
                text="Save Notification Settings", 
                fg_color="#2eb82e", 
                hover_color="#248f24",
                font=("Segoe UI", 12, "bold"),
                command=self.save_noti_settings
            )
            save_noti_btn.pack(side="left", padx=5)
            
            test_email_btn = customtkinter.CTkButton(
                noti_ctrls, 
                text="Test Email Connection", 
                fg_color="#00A8CC", 
                hover_color="#008CA8",
                font=("Segoe UI", 12),
                command=self.send_test_email
            )
            test_email_btn.pack(side="left", padx=5)
            
            test_tg_btn = customtkinter.CTkButton(
                noti_ctrls, 
                text="Test Telegram Bot", 
                fg_color="#7000FF", 
                hover_color="#5700C7",
                font=("Segoe UI", 12),
                command=self.send_test_telegram
            )
            test_tg_btn.pack(side="left", padx=5)

            # Card 4: Info
            info = customtkinter.CTkFrame(self)
            info.pack(fill="x", padx=20, pady=10)
            
            customtkinter.CTkLabel(info, text="System Information", font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=15, pady=(15, 5))
            
            customtkinter.CTkLabel(info, text="App: Web Crawler & Monitor Toolbox v2.1.0", font=("Segoe UI", 12)).pack(anchor="w", padx=15, pady=2)
            customtkinter.CTkLabel(info, text="Author: Antigravity AI Engine", font=("Segoe UI", 12), text_color="gray").pack(anchor="w", padx=15, pady=(2, 15))

        def update_theme(self, choice):
            self.settings["appearance_mode"] = choice.lower()
            save_settings(self.settings)
            customtkinter.set_appearance_mode(choice)
            self.on_change_settings()
            
        def update_behavior(self):
            self.settings["minimize_to_tray"] = self.tray_var.get()
            save_settings(self.settings)
            self.on_change_settings()

        def save_noti_settings_silent(self):
            try:
                port = int(self.email_smtp_port_var.get().strip() or "587")
            except ValueError:
                port = 587
                
            self.settings["notifications"] = {
                "windows_enabled": self.windows_enabled_var.get(),
                "email_enabled": self.email_enabled_var.get(),
                "email_smtp_server": self.email_smtp_server_var.get().strip(),
                "email_smtp_port": port,
                "email_username": self.email_username_var.get().strip(),
                "email_password": self.email_password_var.get().strip(),
                "email_sender": self.email_sender_var.get().strip(),
                "email_recipient": self.email_recipient_var.get().strip(),
                "telegram_enabled": self.telegram_enabled_var.get(),
                "telegram_bot_token": self.telegram_bot_token_var.get().strip(),
                "telegram_chat_id": self.telegram_chat_id_var.get().strip()
            }
            save_settings(self.settings)

        def save_noti_settings(self):
            self.save_noti_settings_silent()
            customtkinter.messagebox.showinfo("Success", "Notification settings saved successfully.")

        def send_test_email(self):
            self.save_noti_settings_silent()
            
            def worker():
                settings = load_settings()
                cfg = settings.get("notifications", {})
                
                smtp_server = cfg.get("email_smtp_server", "")
                sender = cfg.get("email_sender", "")
                recipient = cfg.get("email_recipient", "")
                
                if not (smtp_server and sender and recipient):
                    self.after(0, lambda: customtkinter.messagebox.showerror("Error", "SMTP Server, Sender, and Recipient are required for testing."))
                    return
                
                msg = MIMEText("This is a test notification from Web Crawler & Monitor Toolbox.")
                msg["Subject"] = "Toolbox Test Notification"
                msg["From"] = sender
                msg["To"] = recipient
                
                try:
                    port = int(cfg.get("email_smtp_port", 587))
                    username = cfg.get("email_username", "")
                    password = cfg.get("email_password", "")
                    
                    if port == 465:
                        server = smtplib.SMTP_SSL(smtp_server, port, timeout=10)
                    else:
                        server = smtplib.SMTP(smtp_server, port, timeout=10)
                        server.starttls()
                        
                    if username and password:
                        server.login(username, password)
                    server.sendmail(sender, [recipient], msg.as_string())
                    server.quit()
                    self.after(0, lambda: customtkinter.messagebox.showinfo("Success", "Test email sent successfully! Check your inbox."))
                except Exception as e:
                    self.after(0, lambda exc=e: customtkinter.messagebox.showerror("Test Failed", f"Failed to send email: {exc}"))
                    
            threading.Thread(target=worker, daemon=True).start()

        def send_test_telegram(self):
            self.save_noti_settings_silent()
            
            def worker():
                settings = load_settings()
                cfg = settings.get("notifications", {})
                token = cfg.get("telegram_bot_token", "")
                chat_id = cfg.get("telegram_chat_id", "")
                
                if not (token and chat_id):
                    self.after(0, lambda: customtkinter.messagebox.showerror("Error", "Bot Token and Chat ID are required for testing."))
                    return
                    
                url = f"https://api.telegram.org/bot{token}/sendMessage"
                payload = {
                    "chat_id": chat_id,
                    "text": "🤖 <b>Test Notification</b>\nThis is a test message from Web Crawler & Monitor Toolbox.",
                    "parse_mode": "HTML"
                }
                try:
                    resp = requests.post(url, json=payload, timeout=10)
                    if resp.status_code == 200:
                        self.after(0, lambda: customtkinter.messagebox.showinfo("Success", "Test Telegram message sent successfully!"))
                    else:
                        self.after(0, lambda r=resp: customtkinter.messagebox.showerror("Failed", f"Telegram API returned error: {r.status_code} - {r.text}"))
                except Exception as e:
                    self.after(0, lambda exc=e: customtkinter.messagebox.showerror("Test Failed", f"Failed to send Telegram message: {exc}"))
                    
            threading.Thread(target=worker, daemon=True).start()


    class WebToolboxApp(customtkinter.CTk):
        def __init__(self):
            super().__init__()
            self.settings = load_settings()
            
            # Setup CustomTkinter styling
            customtkinter.set_appearance_mode(self.settings.get("appearance_mode", "dark"))
            customtkinter.set_default_color_theme(self.settings.get("color_theme", "blue"))
            
            # Setup window
            self.title("Web Crawler & Monitor Toolbox")
            self.geometry("1100x720")
            self.minsize(1000, 640)
            
            # Application Icon setup
            icon_path = os.path.join(SCRIPT_DIR, "app_icon.ico")
            if os.path.exists(icon_path):
                try:
                    self.iconbitmap(icon_path)
                except Exception as e:
                    logging.warning(f"Could not load icon bitmap: {e}")

            # Initialize Monitor Engine
            self.monitor_engine = MonitorEngine(os.path.join(SCRIPT_DIR, "monitors_config.json"))
            self.monitor_engine.on_update_callback = self.on_monitor_update
            self.monitor_engine.start()

            # Initialize Crawler attributes
            self.crawler_control = CrawlControl()
            self.crawler_thread = None

            # Layout: Sidebar & Content
            self.sidebar = customtkinter.CTkFrame(self, width=200, corner_radius=0, fg_color="#0F1016")
            self.sidebar.pack(side="left", fill="y")
            
            self.content_container = customtkinter.CTkFrame(self, fg_color="#151722")
            self.content_container.pack(side="right", fill="both", expand=True)

            # Sidebar items
            logo = customtkinter.CTkLabel(self.sidebar, text="WEB TOOLBOX", font=("Segoe UI", 18, "bold"), text_color="#00A8CC")
            logo.pack(padx=20, pady=(25, 20))
            
            self.nav_buttons = {}
            def add_nav_btn(name, text, frame_class_creator):
                btn = customtkinter.CTkButton(
                    self.sidebar, 
                    text=text, 
                    fg_color="transparent",
                    text_color="white" if customtkinter.get_appearance_mode() == "Dark" else "black",
                    hover_color="#2A2D34" if customtkinter.get_appearance_mode() == "Dark" else "#e2e2e7",
                    font=("Segoe UI", 13, "bold"),
                    anchor="w",
                    height=36,
                    command=lambda: self.select_page(name)
                )
                btn.pack(fill="x", padx=10, pady=3)
                self.nav_buttons[name] = btn
                
            add_nav_btn("crawler", "🕸️ Web Crawler", lambda: None)
            add_nav_btn("monitor", "👁️ Website Monitor", lambda: None)
            add_nav_btn("settings", "⚙️ Settings", lambda: None)
            
            # Frames cache
            self.frames = {}
            self.active_frame = None
            
            # Select Default page
            self.select_page("crawler")
            
            # Handle close protocol
            self.protocol("WM_DELETE_WINDOW", self.on_closing)
            self.tray_icon = None

        def select_page(self, name):
            # Highlight selected button
            for n, btn in self.nav_buttons.items():
                if n == name:
                    btn.configure(fg_color="#00A8CC" if self.settings.get("color_theme") == "blue" else "#2eb82e")
                else:
                    btn.configure(fg_color="transparent")
                    
            # Hide current active frame
            if self.active_frame:
                self.active_frame.pack_forget()
                
            # Create frame if not cached
            if name not in self.frames:
                # Resolve creator
                if name == "crawler":
                    self.frames[name] = CrawlerFrame(
                        self.content_container,
                        self.start_crawl,
                        self.stop_crawl,
                        self.toggle_crawl_pause,
                        self.preview_offline,
                        self.export_to_zip,
                        self.settings,
                        fg_color="transparent"
                    )
                elif name == "monitor":
                    self.frames[name] = MonitorFrame(
                        self.content_container,
                        self.monitor_engine,
                        fg_color="transparent"
                    )
                    # Trigger initial update of the monitor list
                    self.frames[name].refresh_list()
                elif name == "settings":
                    self.frames[name] = SettingsFrame(
                        self.content_container,
                        self.settings,
                        self.refresh_settings,
                        fg_color="transparent"
                    )
            
            self.active_frame = self.frames[name]
            self.active_frame.pack(fill="both", expand=True)

        def refresh_settings(self):
            # Re-read visual settings
            customtkinter.set_appearance_mode(self.settings.get("appearance_mode", "dark"))
            # Update default output folder in crawler config if changed
            if "default_output_dir" in self.settings and "crawler" in self.frames:
                self.frames["crawler"].out_var.set(self.settings["default_output_dir"])

        def on_monitor_update(self):
            # Thread safe refresh of monitors list
            self.after(0, self._safe_refresh_monitors)

        def _safe_refresh_monitors(self):
            if "monitor" in self.frames:
                self.frames["monitor"].refresh_list()

        # Web Crawler Threading Controls
        def start_crawl(self):
            if self.crawler_thread and self.crawler_thread.is_alive():
                return
                
            # Read variables
            frame = self.frames["crawler"]
            start_url = frame.url_var.get().strip()
            out_dir = frame.out_var.get().strip()
            
            if not start_url or not out_dir:
                customtkinter.messagebox.showerror("Error", "Start URL and Output Folder are required.")
                return
                
            # Save default output folder in settings
            self.settings["default_output_dir"] = out_dir
            save_settings(self.settings)

            # Build args Namespace
            try:
                scope_map = {
                    "Current Host Only": "host",
                    "Include Subdomains": "subdomain",
                    "Parent Domain & Subdomains": "parent_domain",
                    "Allow Any Domain": "any"
                }
                domain_scope = scope_map.get(frame.domain_scope_var.get(), "host")

                args = argparse.Namespace(
                    start_url=start_url,
                    output_dir=out_dir,
                    max_pages=int(frame.page_var.get()),
                    max_depth=int(frame.depth_var.get()),
                    delay=float(frame.delay_var.get()),
                    html_workers=int(frame.html_workers_var.get()),
                    asset_workers=int(frame.asset_workers_var.get()),
                    respect_robots=frame.respect_var.get(),
                    copies=max(1, int(frame.copies_var.get())),
                    loop=frame.loop_var.get(),
                    verbose=False,
                    gui=True,
                    user_agent="WebCrawlerEnhanced/1.0",
                    headers=parse_headers_str(frame.headers_var.get()),
                    cookies=parse_cookies_str(frame.cookies_var.get()),
                    domain_scope=domain_scope,
                    render_js=frame.render_js_var.get(),
                    complete_clone=frame.complete_clone_var.get(),
                )
            except ValueError as e:
                customtkinter.messagebox.showerror("Error", f"Invalid numerical settings: {e}")
                return

            frame.clear_logs()
            frame.clear_files_log()
            frame.append_log("Starting crawl engine...")
            
            frame.stats_status.configure(text="Status: Running", text_color="#00FF66")
            frame.start_btn.configure(state="disabled")
            frame.pause_btn.configure(state="normal", text="Pause")
            frame.stop_btn.configure(state="normal")
            
            # Reset thread events
            self.crawler_control.stop()
            self.crawler_control._stop.clear()
            self.crawler_control._pause.clear()

            def worker():
                try:
                    run_crawl(args, progress_cb=self.crawler_progress_callback, control=self.crawler_control)
                    self.after(0, lambda: self.finish_crawl("Crawl Finished Successfully"))
                except Exception as exc:
                    self.after(0, lambda exc=exc: self.finish_crawl(f"Crawl Error: {exc}", is_error=True))

            self.crawler_thread = threading.Thread(target=worker, daemon=True)
            self.crawler_thread.start()

        def stop_crawl(self):
            if self.crawler_thread and self.crawler_thread.is_alive():
                self.crawler_control.stop()
                frame = self.frames["crawler"]
                frame.stats_status.configure(text="Status: Stopping...", text_color="#FF6B6B")
                frame.stop_btn.configure(state="disabled")

        def toggle_crawl_pause(self):
            frame = self.frames["crawler"]
            if self.crawler_control._pause.is_set():
                self.crawler_control.resume()
                frame.pause_btn.configure(text="Pause")
                frame.stats_status.configure(text="Status: Running", text_color="#00FF66")
                frame.append_log("Crawl resumed.")
            else:
                self.crawler_control.pause()
                frame.pause_btn.configure(text="Resume")
                frame.stats_status.configure(text="Status: Paused", text_color="#FFB84C")
                frame.append_log("Crawl paused.")

        def crawler_progress_callback(self, message=None, file_path=None, file_size=None, status=None, **stats):
            self.after(0, lambda: self._update_crawler_gui(message, file_path, file_size, status, **stats))

        def _update_crawler_gui(self, message=None, file_path=None, file_size=None, status=None, **stats):
            frame = self.frames["crawler"]
            if message:
                frame.append_log(message)
            if file_path:
                frame.append_file_log(file_path, file_size, status)
            if stats:
                mb = stats.get("mb_downloaded", 0.0)
                speed = stats.get("mb_per_sec", 0.0)
                pages = stats.get("pages", 0)
                max_pages = int(frame.page_var.get())
                pages_limit_str = "∞" if max_pages == 0 else str(max_pages)
                
                frame.stats_pages.configure(text=f"{pages} / {pages_limit_str}")
                frame.stats_data.configure(text=f"{mb:.2f} MB")
                frame.stats_speed.configure(text=f"{speed:.2f} MB/s")
                
                if max_pages > 0:
                    frame.progress_bar.set(min(1.0, pages / max_pages))
                else:
                    frame.progress_bar.set(0.0)

        def preview_offline(self):
            frame = self.frames["crawler"]
            start_url = frame.url_var.get().strip()
            out_dir_str = frame.out_var.get().strip()
            if not start_url or not out_dir_str:
                customtkinter.messagebox.showerror("Error", "Start URL and Output Folder are required.")
                return
            out_dir = resolve_output_dir(out_dir_str)
            
            if not start_url.startswith(("http://", "https://")):
                start_url = "https://" + start_url
            
            rel_path = url_to_local_path(start_url, out_dir, is_html=True)
            
            copies = 1
            try:
                copies = max(1, int(frame.copies_var.get()))
            except ValueError:
                pass
                
            target_dir = out_dir
            if copies > 1:
                target_dir = out_dir / "1"
                
            full_path = target_dir / rel_path
            if not full_path.exists():
                customtkinter.messagebox.showerror("Error", f"Could not find crawled files at:\n{full_path}\nMake sure you have completed the crawl first.")
                return
                
            try:
                port = PreviewServerManager.start_server(target_dir)
                webbrowser.open(f"http://localhost:{port}/{rel_path.as_posix()}")
                frame.append_log(f"Started local preview server at http://localhost:{port} serving {target_dir}")
            except Exception as e:
                customtkinter.messagebox.showerror("Error", f"Failed to start preview server: {e}")

        def export_to_zip(self):
            frame = self.frames["crawler"]
            out_dir_str = frame.out_var.get().strip()
            if not out_dir_str:
                customtkinter.messagebox.showerror("Error", "No output folder selected.")
                return
            out_dir = resolve_output_dir(out_dir_str)
            
            zip_name = out_dir.name + ".zip"
            zip_path = out_dir.parent / zip_name
            
            if not out_dir.exists() or not any(out_dir.iterdir()):
                customtkinter.messagebox.showerror("Error", "Output folder is empty. Nothing to export.")
                return
                
            frame.append_log("Exporting to ZIP...")
            
            def worker():
                try:
                    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                        for root, dirs, files in os.walk(out_dir):
                            for file in files:
                                file_path = Path(root) / file
                                if file_path == zip_path:
                                    continue
                                arcname = file_path.relative_to(out_dir)
                                zipf.write(file_path, arcname)
                    self.after(0, lambda: customtkinter.messagebox.showinfo("Export Successful", f"Offline archive successfully zipped to:\n{zip_path}"))
                    self.after(0, lambda: frame.append_log(f"Exported ZIP to {zip_path}"))
                except Exception as e:
                    self.after(0, lambda: customtkinter.messagebox.showerror("Export Failed", f"Failed to create ZIP: {e}"))
                    
            threading.Thread(target=worker, daemon=True).start()

        def finish_crawl(self, final_msg, is_error=False):
            frame = self.frames["crawler"]
            frame.append_log(f"--- {final_msg} ---")
            frame.stats_status.configure(text="Status: Idle", text_color="gray")
            frame.start_btn.configure(state="normal")
            frame.pause_btn.configure(state="disabled")
            frame.stop_btn.configure(state="disabled")
            
            if is_error:
                customtkinter.messagebox.showerror("Crawl Engine Alert", final_msg)
            else:
                customtkinter.messagebox.showinfo("Crawl Engine Alert", "Web Crawl Task Finished.")

        # System Tray minimizing and exit logic
        def start_tray(self):
            if self.tray_icon is not None:
                return
            icon_path = os.path.join(SCRIPT_DIR, "app_icon.ico")
            if os.path.exists(icon_path):
                img = Image.open(icon_path)
            else:
                img = Image.new("RGB", (64, 64), (0, 168, 204))
                
            def on_restore(icon, item):
                icon.stop()
                self.tray_icon = None
                self.after(0, self.deiconify)
                self.after(0, self.focus_force)
                
            def on_exit(icon, item):
                icon.stop()
                self.tray_icon = None
                self.monitor_engine.stop()
                self.after(0, self.destroy)
                sys.exit(0)
                
            menu = TrayMenu(
                TrayMenuItem("Restore App", on_restore, default=True),
                TrayMenuItem("Exit", on_exit)
            )
            
            self.tray_icon = TrayIcon("WebCrawlerMonitor", img, "Web Crawler & Monitor Toolbox", menu)
            threading.Thread(target=self.tray_icon.run, daemon=True).start()

        def on_closing(self):
            if self.settings.get("minimize_to_tray", True):
                self.withdraw()
                self.start_tray()
            else:
                self.monitor_engine.stop()
                if self.tray_icon:
                    self.tray_icon.stop()
                self.destroy()


def launch_gui():
    if not GUI_AVAILABLE:
        logging.error("GUI modules cannot be imported. Cannot launch GUI.")
        sys.exit(1)
    app = WebToolboxApp()
    app.mainloop()


def main() -> None:
    args = parse_args()
    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")
    
    # Enable GUI if --gui is provided, or if no parameters are specified
    if args.gui or (len(sys.argv) == 1):
        if not GUI_AVAILABLE:
            print("Error: customtkinter, pystray, and pillow are required for GUI mode.")
            sys.exit(1)
        launch_gui()
    else:
        # In CLI mode, parse the string headers/cookies to dicts
        args.headers = parse_headers_str(args.headers)
        args.cookies = parse_cookies_str(args.cookies)
        run_crawl(args)


if __name__ == "__main__":
    main()
