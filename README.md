# Web Crawler & Monitor

An advanced, multithreaded web crawling, mirroring, and monitoring application with a premium GUI interface built using CustomTkinter. This tool allows users to clone websites for offline reading, serve local offline previews with accurate MIME types, monitor websites for text changes and broken links, and receive instant alerts via Windows Toast, Email, or Telegram.

![Web Crawler & Monitor Dashboard](Screenshot_1.jpg)

---

## 🚀 Features

### 1. Advanced Web Crawler (Offline Archiver)
- **Deep Mirroring & Cloning**: Re-creates exact relative directories of the target website under a unified local directory, preserving asset paths.
- **Dynamic Content Crawling**: Integrates a headless Selenium WebDriver option to render dynamic JavaScript pages before saving.
- **Visual Offline Preview**: Host a local web server with one click to view crawled directories exactly as they appear online. Bypasses Windows Registry errors by serving explicit custom MIME mappings for HTML, CSS, JS, and font files.
- **Customizable Scopes**:
  - `Current Host Only`: Crawl only links matching the start URL host.
  - `Include Subdomains`: Expand scope to include subdomains (e.g., `*.example.com`).
  - `Parent Domain & Subdomains`: Allow cross-subdomain crawling for hosts sharing the same root suffix.
  - `Allow Any Domain`: No domain boundaries.
- **Advanced Headers & Cookies**: Add authorization headers or session cookies to crawl password-protected or restricted pages.
- **Thread Tuning**: Tune independent thread pools for downloading HTML pages and downloading supporting assets (images, CSS, JS, fonts).
- **Offline Link Rewriter**: Rewrites hyperlinks in offline HTML to reference local mirrored files, falling back to absolute URL links if they weren't downloaded.

### 2. Website Change & Health Monitor
- **Interval Checks**: Automatically checks target pages at configurable intervals for changes.
- **Broken Link Detection**: Crawls target pages in the background and reports broken/404 URLs instantly.
- **Multi-channel Notifications**:
  - **Windows native Toast Alerts** (sent via PowerShell)
  - **Telegram Bot messages** (configured with bot token and chat ID)
  - **Email Alerts** (via SMTP supporting TLS/SSL encryption and authentication)
- **State Control**: Enable/disable monitors, delete monitored sites, or execute manual checkups instantly.

---

## 🛠️ Tech Stack
- **Interface**: CustomTkinter (Visual dark mode with cyan/purple accents)
- **Networking**: Requests, urllib, Beautiful Soup 4
- **Dynamic Rendering**: Selenium (headless Chrome)
- **Scheduling**: Multi-threaded timers and threading locks
- **HTTP Server**: socketserver / http.server

---

## 📦 Getting Started

### Prerequisites
Make sure you have Python 3.8+ installed.

### Installation
1. Clone this repository:
   ```bash
   git clone https://github.com/MKovacic/web-crawler-and-monitor.git
   cd web-crawler-and-monitor
   ```
2. Install dependencies:
   ```bash
   pip install customtkinter requests beautifulsoup4 selenium
   ```
   *Note: If you plan to use dynamic JS rendering, ensure Google Chrome is installed.*

---

## 💻 How to Run

### Graphical User Interface (GUI)
Run the launcher script or Python file with the `--gui` flag:
- **On Windows**: Double-click `WebCrawlerEnhancedGUI.cmd` or run:
  ```bash
  python web_crawler_enhanced.py --gui
  ```
- **On macOS/Linux**:
  ```bash
  python3 web_crawler_enhanced.py --gui
  ```

### Command Line Interface (CLI)
You can run crawls directly from the command line:
```bash
python web_crawler_enhanced.py https://example.com ./downloaded-sites --max-pages 50 --max-depth 3
```

#### CLI Parameters
| Flag | Type | Default | Description |
| --- | --- | --- | --- |
| `start_url` | Positional | None | The starting URL to crawl |
| `output_dir` | Positional | None | The directory to store mirrored files |
| `--max-pages` | Integer | `0` | Max HTML pages to fetch (`0` = unlimited) |
| `--max-depth` | Integer | `5` | Max depth (`0` = start page only) |
| `--delay` | Float | `0.5` | Delay in seconds between requests |
| `--html-workers` | Integer | `4` | Worker threads fetching HTML pages |
| `--asset-workers`| Integer | `12` | Worker threads downloading assets |
| `--domain-scope` | Choice | `host` | Match criteria (`host`, `subdomain`, `parent_domain`, `any`) |
| `--render-js` | Flag | `False` | Render dynamic JS pages via headless Selenium Chrome |
| `--complete-clone`| Flag | `False` | Mirror with max depth, unlimited pages, and all resources |
| `--user-agent` | String | `WebCrawlerEnhanced/1.0` | Custom User-Agent header |
| `--headers` | String | None | Custom headers format: `"Name:Val,Name2:Val"` |
| `--cookies` | String | None | Custom cookies format: `"name=val;name2=val"` |

---

## ⚙️ Configuration & Alerts Setup

All application settings, including SMTP servers, Telegram credentials, and appearance preferences, are stored locally.

### Email Alerts Setup
Configure these parameters under the Settings tab:
- **SMTP Server**: e.g., `smtp.gmail.com`
- **SMTP Port**: `465` (SSL) or `587` (TLS)
- **Sender Address / Recipient Address**
- **SMTP Auth**: Username and password credentials

### Telegram Bot Setup
1. Message `@BotFather` on Telegram and create a new bot to receive your API token.
2. Create a Telegram channel or group chat, add your bot as an administrator, and get the chat ID (e.g., using `@RawDataBot`).
3. Save the token and Chat ID in the Settings tab.

---

## 📄 License
This project is licensed under the MIT License - see the LICENSE file for details.
