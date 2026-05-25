import os
import json
import time
import uuid
import hashlib
import logging
import threading
import requests
import smtplib
from email.mime.text import MIMEText
from bs4 import BeautifulSoup
from typing import Dict, List, Optional
from pathlib import Path

def send_toast(title: str, message: str):
    """Sends a native Windows Toast notification using PowerShell."""
    env = os.environ.copy()
    env["TOAST_TITLE"] = title
    env["TOAST_MESSAGE"] = message
    
    ps_cmd = """
    $title = $env:TOAST_TITLE
    $message = $env:TOAST_MESSAGE
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
        $toastXml = [xml]$template.GetXml()
        $toastXml.GetElementsByTagName("text")[0].AppendChild($toastXml.CreateTextNode($title)) | Out-Null
        $toastXml.GetElementsByTagName("text")[1].AppendChild($toastXml.CreateTextNode($message)) | Out-Null
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml($toastXml.OuterXml)
        $toast = New-Object Windows.UI.Notifications.ToastNotification $xml
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Web Crawler & Monitor").Show($toast)
    } catch {
        # Silent fallback
    }
    """
    try:
        import subprocess
        subprocess.run(["powershell", "-WindowStyle", "Hidden", "-Command", ps_cmd], env=env, capture_output=True)
    except Exception as e:
        logging.error(f"Error sending toast: {e}")


def load_app_settings() -> dict:
    settings_file = Path(__file__).resolve().parent / "app_settings.json"
    if settings_file.exists():
        try:
            with open(settings_file, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def send_email(settings: dict, subject: str, message_text: str):
    cfg = settings.get("notifications", {})
    if not cfg.get("email_enabled", False):
        return
    smtp_server = cfg.get("email_smtp_server", "")
    smtp_port = int(cfg.get("email_smtp_port", 587))
    username = cfg.get("email_username", "")
    password = cfg.get("email_password", "")
    sender = cfg.get("email_sender", "")
    recipient = cfg.get("email_recipient", "")
    
    if not (smtp_server and sender and recipient):
        logging.warning("Email notifications are enabled but configuration is incomplete.")
        return
        
    msg = MIMEText(message_text)
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    
    try:
        if smtp_port == 465:
            server = smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=10)
        else:
            server = smtplib.SMTP(smtp_server, smtp_port, timeout=10)
            server.starttls()
        
        if username and password:
            server.login(username, password)
        server.sendmail(sender, [recipient], msg.as_string())
        server.quit()
        logging.info("Email alert sent successfully.")
    except Exception as e:
        logging.error(f"Failed to send email notification: {e}")


def send_telegram(settings: dict, message_text: str):
    cfg = settings.get("notifications", {})
    if not cfg.get("telegram_enabled", False):
        return
    token = cfg.get("telegram_bot_token", "")
    chat_id = cfg.get("telegram_chat_id", "")
    
    if not (token and chat_id):
        logging.warning("Telegram notifications are enabled but token or chat_id is missing.")
        return
        
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message_text,
        "parse_mode": "HTML"
    }
    try:
        resp = requests.post(url, json=payload, timeout=10)
        if resp.status_code != 200:
            logging.error(f"Telegram API returned error: {resp.status_code} - {resp.text}")
        else:
            logging.info("Telegram alert sent successfully.")
    except Exception as e:
        logging.error(f"Failed to send Telegram notification: {e}")


def trigger_transition_alerts(name: str, url: str, m_type: str, old_status: str, new_status: str, error_details: str = None, latency: int = 0):
    settings = load_app_settings()
    cfg = settings.get("notifications", {})
    
    alert_subject = ""
    alert_body_text = ""
    alert_body_html = ""
    
    # State transitions
    # 1. Down Transition (Working -> Error)
    if old_status not in ("error", "never") and new_status == "error":
        alert_subject = f"🚨 Website Down: {name}"
        alert_body_text = f"Website Down: {name} is unreachable!\nURL: {url}\nError: {error_details or 'Unknown error'}\nTime: {time.strftime('%Y-%m-%d %H:%M:%S')}"
        alert_body_html = f"🚨 <b>Website Down: {name}</b>\n\nTarget <a href='{url}'>{url}</a> is unreachable!\n<b>Error:</b> {error_details or 'Unknown error'}\n<b>Time:</b> {time.strftime('%Y-%m-%d %H:%M:%S')}"
        
    # 2. Recovery Transition (Error -> Working)
    elif old_status == "error" and new_status in ("no_change", "changed"):
        alert_subject = f"✅ Website Recovered: {name}"
        alert_body_text = f"Website Recovered: {name} is back online.\nURL: {url}\nLatency: {latency} ms\nTime: {time.strftime('%Y-%m-%d %H:%M:%S')}"
        alert_body_html = f"✅ <b>Website Recovered: {name}</b>\n\nTarget <a href='{url}'>{url}</a> is back online!\n<b>Latency:</b> {latency} ms\n<b>Time:</b> {time.strftime('%Y-%m-%d %H:%M:%S')}"
        
    # 3. Content Change Transition (Working -> Changed)
    elif old_status not in ("error", "never") and new_status == "changed":
        alert_subject = f"🔍 Website Content Changed: {name}"
        alert_body_text = f"Website Changed: Content update detected on {name}.\nURL: {url}\nMonitor Type: {m_type}\nTime: {time.strftime('%Y-%m-%d %H:%M:%S')}"
        alert_body_html = f"🔍 <b>Website Changed: {name}</b>\n\nContent update detected on <a href='{url}'>{url}</a>.\n<b>Monitor Type:</b> {m_type}\n<b>Time:</b> {time.strftime('%Y-%m-%d %H:%M:%S')}"
        
    if not alert_subject:
        return

    # Send Windows Toast
    if cfg.get("windows_enabled", True):
        try:
            send_toast(alert_subject, alert_body_text.split('\n')[0] + " " + alert_body_text.split('\n')[1])
        except Exception as e:
            logging.error(f"Failed to send toast: {e}")
        
    # Send Email Alert
    send_email(settings, alert_subject, alert_body_text)
    
    # Send Telegram Alert
    send_telegram(settings, alert_body_html)


def trigger_deep_check_alert(name: str, url: str, old_broken_count: int, new_broken_count: int, broken_links: list):
    settings = load_app_settings()
    cfg = settings.get("notifications", {})
    
    alert_subject = ""
    alert_body_text = ""
    alert_body_html = ""
    
    if old_broken_count == 0 and new_broken_count > 0:
        alert_subject = f"⚠️ Broken Links Detected: {name}"
        links_str = "\n".join(f"- {link} (HTTP {code if code != -1 else 'Err'})" for link, code, err in broken_links[:10])
        if len(broken_links) > 10:
            links_str += f"\n- ... and {len(broken_links) - 10} more."
        alert_body_text = f"Broken links detected on {name}!\nURL: {url}\nTotal Broken: {new_broken_count}\n\nBroken Links:\n{links_str}"
        
        links_html = "<br>".join(f"- <a href='{link}'>{link}</a> (HTTP {code if code != -1 else 'Err'})" for link, code, err in broken_links[:10])
        if len(broken_links) > 10:
            links_html += f"<br>- ... and {len(broken_links) - 10} more."
        alert_body_html = f"⚠️ <b>Broken Links Detected: {name}</b>\n\nOutages found on <a href='{url}'>{url}</a>!\n<b>Total Broken:</b> {new_broken_count}\n\n<b>Broken Links:</b><br>{links_html}"
        
    elif old_broken_count > 0 and new_broken_count == 0:
        alert_subject = f"✅ Broken Links Cleared: {name}"
        alert_body_text = f"All broken links on {name} have been cleared!\nURL: {url}"
        alert_body_html = f"✅ <b>Broken Links Cleared: {name}</b>\n\nAll child links on <a href='{url}'>{url}</a> are now verified and working."
        
    if not alert_subject:
        return
        
    # Send Windows Toast
    if cfg.get("windows_enabled", True):
        try:
            send_toast(alert_subject, alert_body_text.split('\n')[0] + " " + alert_body_text.split('\n')[2])
        except Exception as e:
            logging.error(f"Failed to send toast: {e}")
            
    # Send Email Alert
    send_email(settings, alert_subject, alert_body_text)
    
    # Send Telegram Alert
    send_telegram(settings, alert_body_html)


class Monitor:
    def __init__(
        self,
        name: str,
        url: str,
        interval: float,  # in minutes
        monitor_type: str,  # 'hash', 'selector', 'text_presence'
        selector: Optional[str] = None,
        target_text: Optional[str] = None,
        id: Optional[str] = None,
        active: bool = True,
        last_checked: float = 0.0,
        last_status: str = "never",
        last_value: Optional[str] = None,
        headers: Optional[dict] = None,
        cookies: Optional[dict] = None,
        latency: float = 0.0,
        size: int = 0,
        deep_checking: bool = False,
        deep_check_depth: int = 1,
        deep_check_results: Optional[dict] = None
    ):
        self.id = id or str(uuid.uuid4())[:8]
        self.name = name
        self.url = url
        self.interval = interval
        self.monitor_type = monitor_type
        self.selector = selector
        self.target_text = target_text
        self.active = active
        self.last_checked = last_checked
        self.last_status = last_status
        self.last_value = last_value
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.latency = latency
        self.size = size
        self.deep_checking = deep_checking
        self.deep_check_depth = deep_check_depth
        self.deep_check_results = deep_check_results or {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "interval": self.interval,
            "monitor_type": self.monitor_type,
            "selector": self.selector,
            "target_text": self.target_text,
            "active": self.active,
            "last_checked": self.last_checked,
            "last_status": self.last_status,
            "last_value": self.last_value,
            "headers": self.headers,
            "cookies": self.cookies,
            "latency": self.latency,
            "size": self.size,
            "deep_checking": self.deep_checking,
            "deep_check_depth": self.deep_check_depth,
            "deep_check_results": self.deep_check_results
        }

    @classmethod
    def from_dict(cls, d: dict) -> 'Monitor':
        return cls(
            name=d["name"],
            url=d["url"],
            interval=d["interval"],
            monitor_type=d["monitor_type"],
            selector=d.get("selector"),
            target_text=d.get("target_text"),
            id=d.get("id"),
            active=d.get("active", True),
            last_checked=d.get("last_checked", 0.0),
            last_status=d.get("last_status", "never"),
            last_value=d.get("last_value"),
            headers=d.get("headers"),
            cookies=d.get("cookies"),
            latency=d.get("latency", 0.0),
            size=d.get("size", 0),
            deep_checking=d.get("deep_checking", False),
            deep_check_depth=d.get("deep_check_depth", 1),
            deep_check_results=d.get("deep_check_results")
        )

class MonitorEngine:
    def __init__(self, config_path: str):
        self.config_path = Path(config_path)
        self.monitors: Dict[str, Monitor] = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.load_config()
        self.on_update_callback = None

    def load_config(self):
        with self._lock:
            if not self.config_path.exists():
                self.monitors = {}
                return
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.monitors = {}
                    for item in data:
                        m = Monitor.from_dict(item)
                        self.monitors[m.id] = m
            except Exception as e:
                logging.error(f"Failed to load monitors config: {e}")
                self.monitors = {}

    def save_config(self):
        with self._lock:
            try:
                data = [m.to_dict() for m in self.monitors.values()]
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.config_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=4, ensure_ascii=False)
            except Exception as e:
                logging.error(f"Failed to save monitors config: {e}")

    def add_monitor(self, name: str, url: str, interval: float, monitor_type: str, selector: str = None, target_text: str = None, headers: dict = None, cookies: dict = None, deep_checking: bool = False, deep_check_depth: int = 1) -> Monitor:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        m = Monitor(
            name=name,
            url=url,
            interval=interval,
            monitor_type=monitor_type,
            selector=selector if selector else None,
            target_text=target_text if target_text else None,
            headers=headers,
            cookies=cookies,
            deep_checking=deep_checking,
            deep_check_depth=deep_check_depth
        )
        with self._lock:
            self.monitors[m.id] = m
        self.save_config()
        if self.on_update_callback:
            self.on_update_callback()
        return m

    def delete_monitor(self, id: str):
        with self._lock:
            if id in self.monitors:
                del self.monitors[id]
        self.save_config()
        if self.on_update_callback:
            self.on_update_callback()

    def toggle_monitor(self, id: str, active: bool):
        with self._lock:
            if id in self.monitors:
                self.monitors[id].active = active
                # Reset last check time to check it immediately if re-activated
                if active:
                    self.monitors[id].last_checked = 0.0
        self.save_config()
        if self.on_update_callback:
            self.on_update_callback()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _worker_loop(self):
        while not self._stop_event.is_set():
            due_monitors = []
            now = time.time()
            with self._lock:
                for m in self.monitors.values():
                    if m.active:
                        elapsed_seconds = now - m.last_checked
                        if elapsed_seconds >= m.interval * 60:
                            due_monitors.append(m.id)
            
            for m_id in due_monitors:
                if self._stop_event.is_set():
                    break
                self.check_monitor(m_id)
                
            self._stop_event.wait(5.0)  # Check every 5 seconds for due monitors

    def check_monitor(self, id: str) -> bool:
        """Check webpage. Returns True if changed, False otherwise."""
        with self._lock:
            if id not in self.monitors:
                return False
            m = self.monitors[id]
            url = m.url
            m_type = m.monitor_type
            selector = m.selector
            target_text = m.target_text
            name = m.name
            last_val = m.last_value
            last_status = m.last_status
            active = m.active
            custom_headers = m.headers
            custom_cookies = m.cookies
            
        if not active:
            return False
            
        logging.info(f"Checking monitor {name} ({url})...")
        req_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        if custom_headers:
            req_headers.update(custom_headers)
            
        req_cookies = custom_cookies or {}
        
        start_time = time.perf_counter()
        try:
            resp = requests.get(url, headers=req_headers, cookies=req_cookies, timeout=20)
            latency = int((time.perf_counter() - start_time) * 1000)
            size = len(resp.content)
            
            if resp.status_code != 200:
                self._update_monitor_status(id, "error", f"HTTP {resp.status_code}", latency, size)
                trigger_transition_alerts(name, url, m_type, last_status, "error", f"HTTP {resp.status_code}", latency)
                return False
            
            soup = BeautifulSoup(resp.content, "html.parser")
            
            def clean_text(s):
                return " ".join(s.get_text(separator=' ', strip=True).split())
            
            changed = False
            new_value = None
            
            if m_type == "hash":
                text = clean_text(soup)
                new_value = hashlib.sha256(text.encode("utf-8")).hexdigest()
                if last_val is not None and last_val != new_value:
                    changed = True
            
            elif m_type == "selector":
                if not selector:
                    self._update_monitor_status(id, "error", "No selector specified", latency, size)
                    trigger_transition_alerts(name, url, m_type, last_status, "error", "No selector specified", latency)
                    return False
                elements = soup.select(selector)
                if not elements:
                    new_value = "selector_not_found"
                    if last_val is not None and last_val != new_value:
                        changed = True
                else:
                    text = " ".join(clean_text(el) for el in elements)
                    new_value = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    if last_val is not None and last_val != new_value:
                        changed = True
            
            elif m_type == "text_presence":
                if not target_text:
                    self._update_monitor_status(id, "error", "No target text specified", latency, size)
                    trigger_transition_alerts(name, url, m_type, last_status, "error", "No target text specified", latency)
                    return False
                text = clean_text(soup)
                found = target_text.lower() in text.lower()
                new_value = "present" if found else "absent"
                if last_val == "absent" and new_value == "present":
                    changed = True
            
            new_status = "changed" if changed else "no_change"
            self._update_monitor_status(id, new_status, new_value, latency, size)
            trigger_transition_alerts(name, url, m_type, last_status, new_status, latency=latency)
            
            # Deep Outage/Broken Link checking
            deep_checking = False
            deep_check_depth = 1
            old_deep_results = {}
            with self._lock:
                if id in self.monitors:
                    deep_checking = self.monitors[id].deep_checking
                    deep_check_depth = self.monitors[id].deep_check_depth
                    old_deep_results = getattr(self.monitors[id], "deep_check_results", {}) or {}

            if deep_checking:
                from urllib.parse import urljoin, urlparse
                from concurrent.futures import ThreadPoolExecutor
                
                base_parsed = urlparse(url)
                base_host = base_parsed.netloc.lower()
                
                links_to_check = set()
                for a_tag in soup.find_all("a", href=True):
                    href = a_tag["href"].strip()
                    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                        continue
                    abs_href = urljoin(url, href)
                    parsed_href = urlparse(abs_href)
                    if parsed_href.netloc.lower() == base_host and parsed_href.scheme.startswith("http"):
                        normalized = parsed_href.scheme + "://" + parsed_href.netloc + parsed_href.path
                        if parsed_href.query:
                            normalized += "?" + parsed_href.query
                        links_to_check.add(normalized)
                        
                links_list = list(links_to_check)[:40]
                broken_links = []
                
                def check_link(link_url):
                    try:
                        head_resp = requests.head(link_url, headers=req_headers, cookies=req_cookies, timeout=10, allow_redirects=True)
                        code = head_resp.status_code
                        if code in (404, 405, 501):
                            get_resp = requests.get(link_url, headers=req_headers, cookies=req_cookies, timeout=10, allow_redirects=True, stream=True)
                            code = get_resp.status_code
                            get_resp.close()
                        return link_url, code, None
                    except Exception as ex:
                        return link_url, -1, str(ex)
                        
                if links_list:
                    with ThreadPoolExecutor(max_workers=8) as executor:
                        futures = [executor.submit(check_link, link) for link in links_list]
                        for fut in futures:
                            try:
                                link_url, code, err = fut.result()
                                if code >= 400 or code == -1:
                                    broken_links.append((link_url, code, err))
                            except Exception:
                                pass
                                
                deep_results = {
                    "total_checked": len(links_list),
                    "broken_count": len(broken_links),
                    "broken_links": broken_links
                }
                
                with self._lock:
                    if id in self.monitors:
                        self.monitors[id].deep_check_results = deep_results
                self.save_config()
                
                old_broken_count = old_deep_results.get("broken_count", 0)
                new_broken_count = deep_results["broken_count"]
                
                trigger_deep_check_alert(name, url, old_broken_count, new_broken_count, broken_links)
                
            return changed
                
        except Exception as e:
            latency = int((time.perf_counter() - start_time) * 1000)
            logging.error(f"Error checking monitor {name}: {e}")
            self._update_monitor_status(id, "error", None, latency, 0)
            trigger_transition_alerts(name, url, m_type, last_status, "error", str(e), latency)
            return False

    def _update_monitor_status(self, id: str, status: str, new_value: Optional[str], latency: float = 0.0, size: int = 0):
        with self._lock:
            if id in self.monitors:
                m = self.monitors[id]
                m.last_status = status
                m.last_checked = time.time()
                m.latency = latency
                m.size = size
                if new_value is not None:
                    m.last_value = new_value
        self.save_config()
        if self.on_update_callback:
            self.on_update_callback()
