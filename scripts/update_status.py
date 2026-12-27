#!/usr/bin/env python3
"""Collect workflow health and project-specific business outcomes for the status dashboard."""
import json
import os
import copy
import re
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from html import unescape
from zoneinfo import ZoneInfo

OWNER = "47tsai"
# Only repositories listed here are monitored. Add new repositories manually.
MONITORED_REPOS = (
    "status",
    "free-game",
    "sc-auto-claim",
    "apktwsign",
    "bahasign",
    "nav",
    "merch",
    "h",
)
TOKEN = os.environ.get("GH_TOKEN", "")
HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "47tsai-status-dashboard",
}
if TOKEN:
    HEADERS["Authorization"] = "Bearer " + TOKEN

# The presentation profile is deliberately separate from GitHub's generic run status.
PROFILES = {
    "status": {"kind": "dashboard", "title": "Chi Status 監控儀表板"},
    "vps-01": {"kind": "vps", "title": "VPS-01 · Oracle Cloud"},
    "vps-02": {"kind": "vps", "title": "VPS-02 · Oracle Cloud"},
    "sc-auto-claim": {"kind": "claim", "title": "荒野亂鬥自動領取"},
    "free-game": {"kind": "freegame", "title": "限免遊戲通知"},
    "apktwsign": {"kind": "checkin", "title": "APK.TW 自動簽到"},
    "bahasign": {"kind": "checkin", "title": "巴哈姆特自動簽到"},
    "h": {"kind": "deploy", "title": "H", "health_url": "https://h.chi.qzz.io/"},
    "nav": {"kind": "deploy", "title": "Chi 的工具箱", "health_url": "https://nav.chi.qzz.io/"},
    "merch": {"kind": "deploy", "title": "周邊收藏網", "health_url": "https://merch.chi.qzz.io/"},
    "vaultwarden-service": {"kind": "website", "title": "Vaultwarden", "health_url": "https://vault.chi.qzz.io/alive", "service_name": "Vaultwarden", "health_path": "/alive"},
    "chi-auth-service": {"kind": "website", "title": "Chi Auth", "health_url": "https://auth.chi.qzz.io/", "service_name": "Chi Auth", "health_path": "/"},
    "chi-home": {"kind": "website", "title": "Chi 個人主站", "health_url": "https://chi.qzz.io/", "service_name": "Chi 個人主站", "health_path": "/"},
    "sub-service": {"kind": "website", "title": "SubsTracker", "health_url": "https://sub.chi.qzz.io/", "service_name": "SubsTracker", "health_path": "/"},
    "sms-service": {"kind": "website", "title": "Chi SMS", "health_url": "https://sms.chi.qzz.io/health", "service_name": "Chi SMS", "health_path": "/health"},
}

# Public endpoints probed per VPS host card, with the HTTP 200 threshold
# that counts the host as operational. VPS-01 has three endpoints and needs
# at least two; VPS-02 exposes a single public endpoint (the Free Games
# Claimer noVNC login page), so one healthy endpoint is enough.
VPS_ENDPOINTS = {
    "vps-01": {
        "services": [
            ("Alist", "https://alist.chi.qzz.io/"),
            ("BiliTool", "https://bili.chi.qzz.io/"),
            ("Twitch Drops Miner", "https://twitch.chi.qzz.io/"),
        ],
        "threshold": 2,
    },
    "vps-02": {
        "services": [
            ("免費遊戲自動領取", "https://fgc.chi.qzz.io/"),
        ],
        "threshold": 1,
    },
}
RAW_BASE = "https://raw.githubusercontent.com/{}/{}/main/{}"
TAIPEI_TZ = ZoneInfo("Asia/Taipei")

# Repositories triggered by cron-job.org must fail visibly if dispatches stop.
# Thresholds include generous room for delayed queues and occasional slow runs.
SCHEDULED_RUN_MAX_AGE = {
    "status": 25 * 60,
    "sc-auto-claim": 10 * 60 * 60,
    "free-game": 8 * 60 * 60,
    "apktwsign": 16 * 60 * 60,
    "bahasign": 16 * 60 * 60,
}


def reset_cycle_date(value, reset_hour):
    """Return the service cycle date for a datetime, using Taiwan local time.

    Naive datetimes are interpreted as Taiwan wall-clock time; aware datetimes
    are converted to Asia/Taipei before applying the reset boundary.
    """
    if value.tzinfo is not None:
        value = value.astimezone(TAIPEI_TZ).replace(tzinfo=None)
    return (value - timedelta(hours=reset_hour)).date()

def _is_transient(exc):
    """True for failures worth one retry: rate limits, 5xx, network errors."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, (urllib.error.URLError, OSError))

def get_json(url):
    # A single transient API failure used to flip a card to the stale
    # fallback (unknown) for one cycle and back the next, churning a
    # commit pair. Retry transient failures; real errors still raise.
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.load(response)
        except Exception as exc:
            if attempt == 2 or not _is_transient(exc):
                raise
            time.sleep(1.5 * (attempt + 1))

def get_text(url, headers=None):
    req = urllib.request.Request(
        url, headers=headers or {"User-Agent": "47tsai-status-dashboard"})
    with urllib.request.urlopen(req, timeout=12) as response:
        return response.read().decode("utf-8", errors="replace")

def raw(repo, path):
    """Fetch a business record file from another monitored repository.

    This used to be a single unauthenticated raw.githubusercontent.com
    request. From shared Actions runner IPs that intermittently failed
    (several repositories at once), flipping cards to unknown
    (來源紀錄讀取失敗) for one 10-minute cycle and back the next — the
    dominant source of status.json churn commits. Prefer the
    authenticated Contents API (same auth path as the workflow-runs
    fetch, which does not flap), fall back to the raw URL, and retry
    transient failures on each route. Only a failure on every route
    returns None, so the unknown classification still means the record
    genuinely could not be read; the success/failure判定 is unchanged.
    """
    routes = (
        (f"https://api.github.com/repos/{OWNER}/{repo}/contents/{path}?ref=main",
         {**HEADERS, "Accept": "application/vnd.github.raw+json"}),
        (RAW_BASE.format(OWNER, repo, path),
         {"User-Agent": "47tsai-status-dashboard"}),
    )
    last_exc = None
    for url, headers in routes:
        for attempt in range(2):
            try:
                return get_text(url, headers)
            except Exception as exc:
                last_exc = exc
                if attempt == 0 and _is_transient(exc):
                    time.sleep(1.5)
                    continue
                break
    print(f"Optional business record unavailable: {repo}/{path}: {last_exc}")
    return None

def parse_json(text):
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None

def taipei_time(value):
    if not value:
        return "尚無紀錄"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value)



def parse_checkin_record(record):
    """Extract a check-in timestamp and result from supported README formats."""
    if not record:
        return None, None
    timestamp = None
    status_line = None
    # "已記錄今日成功通知" is the full phrase bahasign writes for a
    # successful check-in. Keep the whole phrase: the shorter "成功通知"
    # would also match negated wordings such as "未發送成功通知".
    status_markers = ("簽到成功", "今日已簽到", "簽到失敗", "執行完成，結果未知", "已記錄今日成功通知")
    for line in record.splitlines():
        if line.lower().startswith("last run:"):
            timestamp = line.split(":", 1)[1].strip()
        if any(marker in line for marker in status_markers):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) >= 3 and re.search(r"\d{4}[-/]\d{2}[-/]\d{2}", cells[-2]):
                timestamp = cells[-2]
                status_line = cells[-1]
            elif len(cells) >= 2:
                # Two-column "label | value" row, e.g. bahasign's 執行結果
                # row: the value cell is the result text, verbatim.
                status_line = cells[-1]
            else:
                status_line = re.sub(r"^[|\s#>*-]+", "", line).strip()
            if status_line.startswith("Result:"):
                status_line = status_line.split(":", 1)[1].strip()
            if status_line:
                break
    if not timestamp:
        match = re.search(r"\|[^|]+\|\s*(\d{4}[-/]\d{2}[-/]\d{2}[^|]*)\|", record)
        if match:
            timestamp = match.group(1).strip()
    return timestamp, status_line


def classify_checkin_result(timestamp, status_line, now=None, reset_hour=0, source_available=True):
    """Classify a check-in record against the current Taiwan reset cycle.

    A readable old record is not evidence of today's outcome. Missing or
    unparsable timestamps remain unknown rather than inheriting a prior result.
    """
    if not source_available:
        return {
            "business_status": "unknown",
            "business_label": "來源紀錄讀取失敗，無法確認簽到結果",
            "displayed_result": "監控端無法讀取來源檔，請檢查來源儲存庫或連線",
            "tone": "normal",
        }

    status_line = unescape(status_line or "")
    # Do not treat a positive phrase embedded in an explicit negation as success.
    negated_success = any(marker in status_line for marker in (
        "未簽到成功", "尚未簽到成功", "並未簽到成功",
        "未成功", "尚未成功", "並未成功",
    ))
    has_success_marker = bool(
        status_line
        and not negated_success
        and ("簽到成功" in status_line or "今日已簽到" in status_line
             or "已記錄今日成功通知" in status_line)
    )
    has_failure_marker = bool(status_line and "簽到失敗" in status_line)
    conflicting_result = has_success_marker and has_failure_marker
    success = has_success_marker and not has_failure_marker
    failure = has_failure_marker and not has_success_marker
    recorded_at = None
    if timestamp:
        normalized = timestamp.strip().replace("/", "-")
        try:
            recorded_at = datetime.fromisoformat(normalized)
        except ValueError:
            for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
                try:
                    recorded_at = datetime.strptime(normalized, fmt)
                    break
                except ValueError:
                    continue

    now_taipei = now or datetime.now(TAIPEI_TZ)
    if now_taipei.tzinfo is not None:
        now_taipei = now_taipei.astimezone(TAIPEI_TZ)
    current_cycle = reset_cycle_date(now_taipei, reset_hour)
    if recorded_at and recorded_at.tzinfo is not None:
        recorded_local = recorded_at.astimezone(TAIPEI_TZ).replace(tzinfo=None)
    else:
        # Source repositories publish Taiwan local wall-clock timestamps.
        recorded_local = recorded_at
    recorded_cycle = reset_cycle_date(recorded_local, reset_hour) if recorded_local else None
    if timestamp and recorded_at is None:
        return {
            "business_status": "unknown",
            "business_label": "時間戳記格式錯誤，無法確認今日結果",
            "displayed_result": "簽到時間無法解析，請檢查來源紀錄格式",
            "tone": "normal",
        }

    now_local = now_taipei.replace(tzinfo=None)
    if recorded_local and recorded_local > now_local:
        return {
            "business_status": "unknown",
            "business_label": "紀錄時間晚於目前時間，無法確認簽到結果",
            "displayed_result": "來源紀錄時間在未來，請檢查來源時區或時間格式",
            "tone": "normal",
        }

    if recorded_cycle != current_cycle:
        return {
            "business_status": "unknown",
            "business_label": "紀錄過期，等待今日更新" if timestamp else "缺少簽到時間，無法確認今日結果",
            "displayed_result": "紀錄過期，尚未確認今日簽到" if timestamp else "缺少時間戳記，無法確認",
            "tone": "normal",
        }

    if conflicting_result:
        return {
            "business_status": "unknown",
            "business_label": "簽到結果文字互相矛盾，無法判讀",
            "displayed_result": "來源紀錄同時包含成功與失敗標記，請檢查原始紀錄",
            "tone": "normal",
        }

    business_status = "success" if success else "failure" if failure else "unknown"
    if success and "已記錄今日成功通知" in status_line:
        # bahasign writes its success as a full sentence
        # ("✅ 已記錄今日成功通知，當天後續不再發送 Discord 訊息");
        # as a card title that is too long, so map only success recognised
        # via that phrase to the short label the other check-in cards use.
        # displayed_result below keeps the verbatim source line, so the
        # details row still shows the original record as evidence.
        business_label = "✅ 簽到成功"
    else:
        business_label = status_line or "紀錄格式無法判讀"
    return {
        "business_status": business_status,
        "business_label": business_label,
        "displayed_result": status_line or "無法判讀",
        "tone": "good" if success else "bad" if failure else "normal",
    }


def metric(label, value, tone="normal"):
    return {"label": label, "value": str(value) if value is not None else "－", "tone": tone}

def inspect_page_content(status, content_type, body, final_url):
    """Distinguish an HTTP response from a plausible application page."""
    text = body or ""
    lowered = text.lower()
    title_match = re.search(r"<title\b[^>]*>(.*?)</title\s*>", text, re.IGNORECASE | re.DOTALL)
    title = unescape(re.sub(r"\s+", " ", title_match.group(1)).strip())[:120] if title_match else ""
    access_page = (
        "/cdn-cgi/access/login" in (final_url or "").lower()
        or ("cloudflare access" in lowered and
            any(term in lowered for term in ("one-time pin", "login", "email address", "access policy")))
    )
    if access_page:
        return {"ok": None, "protected": True, "title": title, "reason": "Cloudflare Access 登入頁"}
    if not 200 <= status < 400:
        return {"ok": False, "protected": False, "title": title, "reason": f"HTTP {status}"}
    if not text.strip():
        return {"ok": False, "protected": False, "title": title, "reason": "回應內容為空"}
    signals = []
    if "html" in (content_type or "").lower():
        if re.search(r"<script\b", text, re.IGNORECASE):
            signals.append("script")
        if re.search(r"\bid=[^>]*\b(?:app|root|__next|__nuxt|q-app)\b", text, re.IGNORECASE):
            signals.append("app-root")
        if re.search(r"<meta\b[^>]*name=[^>]*viewport", text, re.IGNORECASE):
            signals.append("viewport")
    error_titles = ("404", "not found", "access denied", "bad gateway", "service unavailable",
                    "internal server error", "just a moment", "attention required")
    if title and any(term in title.lower() for term in error_titles):
        return {"ok": False, "protected": False, "title": title, "reason": f"疑似錯誤／挑戰頁：{title}"}
    # Some proxy/server error pages return HTTP 200 and omit <title>; catch
    # recognizable standalone error headings without matching ordinary prose.
    error_body_patterns = (
        r"<h1\b[^>]*>\s*(?:404\s+not found|page not found|bad gateway|service unavailable|gateway timeout|internal server error)\s*</h1\s*>",
        r"<title\b[^>]*>\s*(?:502|503|504)\s*</title\s*>",
        r"<center>\s*nginx\s*</center>",
        r"cloudflare\s+ray\s+id",
    )
    if any(re.search(pattern, lowered, re.IGNORECASE) for pattern in error_body_patterns):
        return {"ok": False, "protected": False, "title": title, "reason": "疑似伺服器錯誤頁（HTTP 狀態碼未能反映內容）"}
    if "html" in (content_type or "").lower() and not title:
        # Treat a non-empty HTTP 2xx/3xx response as reachable even when a page omits <title>.
        return {"ok": True, "protected": False, "title": title,
                "reason": "HTTP 回應正常（HTML 無 title，略過標題檢查）", "signals": signals}
    return {"ok": True, "protected": False, "title": title, "reason": "HTTP 與基本頁面內容檢查通過"}


def health_check(url):
    """Probe once, and re-probe once before reporting a failure.

    A single transient probe failure (timeout, brief 5xx) used to flip a
    card to failure for one cycle and back the next, churning commits
    and risking a false Discord alert. The判定 is unchanged: the retry
    must still pass the same HTTP/content checks, and a genuinely down
    endpoint fails both probes.
    """
    result = _health_check_once(url)
    if result is not None and result.get("ok") is False:
        time.sleep(2)
        result = _health_check_once(url)
    return result

def _health_check_once(url):
    """Check HTTP status plus basic page content; this is not a full end-to-end test."""
    if not url:
        return None
    started = datetime.now(timezone.utc)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "47tsai-status-healthcheck"})
        with urllib.request.urlopen(req, timeout=12) as response:
            status = response.status
            final_url = response.geturl()
            content_type = response.headers.get("Content-Type", "")
            body = response.read(65536).decode("utf-8", errors="replace")
        elapsed_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        inspected = inspect_page_content(status, content_type, body, final_url)
        return {"ok": inspected["ok"], "reachable": True, "protected": inspected["protected"],
                "status": status, "url": url, "final_url": final_url, "latency_ms": elapsed_ms,
                "content_type": content_type, "title": inspected["title"],
                "content_reason": inspected["reason"], "content_signals": inspected.get("signals", [])}
    except urllib.error.HTTPError as exc:
        elapsed_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        return {"ok": False, "reachable": True, "protected": False, "status": exc.code, "url": url,
                "final_url": exc.geturl(), "latency_ms": elapsed_ms, "content_reason": f"HTTP {exc.code}"}
    except Exception as exc:
        elapsed_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        return {"ok": False, "reachable": False, "protected": False, "status": "連線失敗", "url": url,
                "latency_ms": elapsed_ms, "error": str(exc)[:160], "content_reason": "DNS、TLS、逾時或連線錯誤"}

def format_unknown_health_detail(check):
    """Format an inconclusive endpoint check without repeating its status phrase."""
    reason = (check or {}).get("content_reason") or "回應內容不足以確認頁面健康"
    if reason.startswith("HTML 缺少 title，內容狀態未能確認"):
        reason = "HTML 缺少 title"
        signals = (check or {}).get("content_signals") or []
        signal_labels = []
        if "script" in signals:
            signal_labels.append("script")
        if "app-root" in signals:
            signal_labels.append("應用程式根容器")
        if "viewport" in signals:
            signal_labels.append("viewport")
        if signal_labels:
            reason += "（頁面包含 " + "、".join(signal_labels) + "）"
    elif reason.startswith("內容狀態未能確認"):
        reason = re.sub(r"^內容狀態未能確認[：:，, ]*", "", reason).strip()
    if not reason:
        reason = "回應內容不足以確認頁面健康"
    status = (check or {}).get("status", "未知")
    return f"狀態未確認 · {reason} · HTTP {status}"


def normalize_run_status(run):
    """Return a conclusion for completed runs, otherwise the live run status."""
    if not isinstance(run, dict):
        return "unknown"
    if run.get("status") == "completed":
        return run.get("conclusion") or "unknown"
    return run.get("status") or "unknown"

def classify_claim_state(state, now=None, reset_hour=16):
    """Classify one Brawl Stars claim record without trusting stale or malformed state."""
    unknown = {"result": "本輪尚未確認", "tone": "normal"}
    if not isinstance(state, dict):
        return {**unknown, "time": "尚無紀錄"}

    stamp = state.get("lastClaimAt")
    if not stamp:
        return {**unknown, "time": taipei_time(stamp)}

    try:
        claim_dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return {**unknown, "time": taipei_time(stamp)}

    now_taipei = now or datetime.now(TAIPEI_TZ)
    if now_taipei.tzinfo is not None:
        now_taipei = now_taipei.astimezone(TAIPEI_TZ)
    now_local = now_taipei.replace(tzinfo=None)

    if claim_dt.tzinfo is not None:
        claim_local = claim_dt.astimezone(TAIPEI_TZ).replace(tzinfo=None)
    else:
        claim_local = claim_dt

    if claim_local > now_local:
        return {**unknown, "time": taipei_time(stamp)}
    if reset_cycle_date(claim_local, reset_hour) != reset_cycle_date(now_local, reset_hour):
        return {**unknown, "time": taipei_time(stamp)}

    success = state.get("success")
    result_text = state.get("lastResult")
    if success is True and result_text in (None, "", "成功"):
        return {"result": "成功", "tone": "good", "time": taipei_time(stamp)}
    if success is False and result_text in (None, "", "失敗"):
        return {"result": "失敗", "tone": "bad", "time": taipei_time(stamp)}
    return {**unknown, "time": taipei_time(stamp)}


def business_data(repo_name, run):
    profile = PROFILES.get(repo_name, {})
    kind = profile.get("kind", "generic")
    result = {"kind": kind, "title": profile.get("title", repo_name),
              "business_status": "unknown", "business_label": "尚未建立業務紀錄",
              "metrics": [], "details": [], "evidence_url": None}
    if kind == "claim":
        states = []
        taipei_tz = __import__("zoneinfo").ZoneInfo("Asia/Taipei")
        now_taipei = datetime.now(taipei_tz)
        # Brawl Stars daily claim cycle resets at 16:00 Taiwan time.
        current_cycle = reset_cycle_date(now_taipei, 16)
        for account_id, account_label in [("A", "帳號 A"), ("B", "帳號 B")]:
            state = parse_json(raw(repo_name, f"claim_state_{account_id}.json"))
            classified = classify_claim_state(state, now_taipei, 16)
            states.append({"label": account_label, **classified})
        good = sum(1 for s in states if s["result"] == "成功")
        bad = sum(1 for s in states if s["result"] == "失敗")
        current = sum(1 for s in states if s["result"] in ("成功", "失敗"))
        result["business_status"] = "success" if current == len(states) and bad == 0 and good == len(states) else "failure" if bad else "unknown"
        result["business_label"] = (
            f"{good}/{len(states)} 個帳號成功" if current == len(states) and good == len(states)
            else f"{good}/{len(states)} 個帳號成功，{bad} 個失敗" if bad
            else "本輪領取結果待確認"
        )
        result["metrics"] = [metric("本輪成功帳號", f"{good}/{len(states)}", "good" if states and current == len(states) and good == len(states) else "normal"),
                             metric("最近領取", max((s["time"] for s in states), default="尚無紀錄"))]
        result["details"] = states
        result["evidence_url"] = f"https://github.com/{OWNER}/{repo_name}/tree/main"
    elif kind == "freegame":
        workflow_data = get_json(
            f"https://api.github.com/repos/{OWNER}/{repo_name}/actions/runs?per_page=100"
        )
        workflow_runs = workflow_data.get("workflow_runs", [])
        ingest_runs = [item for item in workflow_runs
                       if item.get("path") == ".github/workflows/ingest.yml"]
        fgc_runs = [item for item in workflow_runs
                    if item.get("path") == ".github/workflows/fgc-sync.yml"]
        ingest_run = ingest_runs[0] if ingest_runs else None
        fgc_run = fgc_runs[0] if fgc_runs else None
        ingest_status = normalize_run_status(ingest_run)
        fgc_status = normalize_run_status(fgc_run)

        catalog = parse_json(raw(repo_name, "data/catalog/games.json"))
        outbox = parse_json(raw(repo_name, "data/operations/notifications.json"))
        records = catalog.get("records") if isinstance(catalog, dict) else None
        notifications = outbox.get("records") if isinstance(outbox, dict) else None
        catalog_available = isinstance(records, list)
        notifications_available = isinstance(notifications, list)
        records = records if catalog_available else []
        notifications = notifications if notifications_available else []
        total_games = len(records)
        total_articles = len({item.get("article_url") for item in records
                              if isinstance(item, dict) and item.get("article_url")})
        sent_notifications = sum(1 for item in notifications
                                 if isinstance(item, dict) and item.get("status") == "sent")
        new_games = 0
        new_articles = 0
        state_commit_time = None
        fresh_state_commit = False
        try:
            commits = get_json(
                f"https://api.github.com/repos/{OWNER}/{repo_name}/commits"
                "?path=data/catalog/games.json&per_page=1"
            )
            if commits:
                latest = commits[0]
                state_commit_time = (
                    latest.get("commit", {}).get("committer", {}).get("date")
                    or latest.get("commit", {}).get("author", {}).get("date")
                )
                if state_commit_time and (ingest_run or {}).get("created_at"):
                    committed = datetime.fromisoformat(state_commit_time.replace("Z", "+00:00"))
                    started = datetime.fromisoformat(ingest_run["created_at"].replace("Z", "+00:00"))
                    fresh_state_commit = committed >= started
                if fresh_state_commit:
                    detail = get_json(
                        f"https://api.github.com/repos/{OWNER}/{repo_name}/commits/{latest['sha']}"
                    )
                    for changed in detail.get("files", []):
                        if changed.get("filename") != "data/catalog/games.json":
                            continue
                        patch = changed.get("patch") or ""
                        added_ids = [
                            line for line in patch.splitlines()
                            if line.startswith("+") and not line.startswith("+++")
                            and re.search(r'"id"\s*:\s*"game_', line)
                        ]
                        added_articles = [
                            line for line in patch.splitlines()
                            if line.startswith("+") and not line.startswith("+++")
                            and re.search(r'"article_url"\s*:\s*"https?://', line)
                        ]
                        new_games = len(added_ids)
                        new_articles = min(new_games, len(added_articles))
        except Exception as exc:
            print(f"Could not inspect latest game-catalog diff: {exc}")

        if not catalog_available or not notifications_available:
            result["business_status"] = "unknown"
            result["business_label"] = "遊戲目錄或通知紀錄無法讀取"
        elif "failure" in (ingest_status, fgc_status):
            result["business_status"] = "failure"
            result["business_label"] = "4Gamers 掃描或 FGC 同步失敗"
        elif "running" in (ingest_status, fgc_status):
            result["business_status"] = "running"
            result["business_label"] = "4Gamers 掃描或 FGC 同步進行中"
        elif ingest_status == "success" and fgc_status == "success":
            result["business_status"] = "success"
            result["business_label"] = (
                f"自動化正常 · 本輪新增 {new_games} 款遊戲"
                if new_games else "4Gamers 掃描與 FGC 同步正常"
            )
        else:
            result["business_status"] = "unknown"
            result["business_label"] = "掃描或同步結果待確認"

        result["metrics"] = [
            metric("本輪新增遊戲", new_games, "good" if new_games else "normal"),
            metric("本輪新增文章", new_articles),
            metric("累積遊戲／文章", f"{total_games}／{total_articles}"),
            metric("已送出通知", sent_notifications),
        ]
        result["details"] = [
            {"label": "4Gamers RSS 掃描",
             "result": ingest_status,
             "time": taipei_time((ingest_run or {}).get("updated_at")),
             "tone": "good" if ingest_status == "success" else "bad" if ingest_status == "failure" else "normal"},
            {"label": "FGC 領取同步",
             "result": fgc_status,
             "time": taipei_time((fgc_run or {}).get("updated_at")),
             "tone": "good" if fgc_status == "success" else "bad" if fgc_status == "failure" else "normal"},
            {"label": "遊戲目錄 data/catalog/games.json",
             "result": f"可讀取 · {total_games} 筆遊戲" if catalog_available else "無法讀取或格式錯誤",
             "time": taipei_time(catalog.get("updated_at")) if catalog_available else "",
             "tone": "good" if catalog_available else "bad"},
            {"label": "通知紀錄 data/operations/notifications.json",
             "result": f"可讀取 · {sent_notifications} 則已送出" if notifications_available else "無法讀取或格式錯誤",
             "time": taipei_time(outbox.get("updated_at")) if notifications_available else "",
             "tone": "good" if notifications_available else "bad"},
        ]
        result["evidence_url"] = f"https://github.com/{OWNER}/{repo_name}/tree/main/data"
    elif kind == "checkin":
        record = raw(repo_name, "activity.md") if repo_name == "apktwsign" else raw(repo_name, "README.md")
        timestamp, status_line = parse_checkin_record(record)
        classification = classify_checkin_result(timestamp, status_line, reset_hour=0, source_available=record is not None)
        business_status = classification["business_status"]
        business_label = classification["business_label"]
        displayed_result = classification["displayed_result"]
        tone = classification["tone"]
        result["business_status"] = business_status
        result["business_label"] = business_label
        result["metrics"] = [metric("業務狀態", "成功" if business_status == "success" else "失敗" if business_status == "failure" else "待確認", tone),
                             metric("最近簽到", timestamp or "尚無紀錄")]
        result["details"] = [{"label": "來源紀錄", "result": displayed_result, "time": timestamp or "尚無紀錄", "tone": tone}]
        evidence_file = "activity.md" if repo_name == "apktwsign" else "README.md"
        result["evidence_url"] = f"https://github.com/{OWNER}/{repo_name}/blob/main/{evidence_file}"
    elif kind == "dashboard":
        status = (run or {}).get("status")
        result["business_status"] = "running" if status in ("in_progress", "queued", "waiting", "requested") else "success" if status == "success" else "failure" if status == "failure" else "unknown"
        result["business_label"] = "儀表板正在更新" if result["business_status"] == "running" else "資料更新成功" if result["business_status"] == "success" else "資料更新失敗" if result["business_status"] == "failure" else "等待資料更新"
        result["metrics"] = [metric("監控範圍", "公開儲存庫"), metric("更新頻率", "每 10 分鐘自動更新"), metric("資料更新狀態", result["business_label"], "good" if result["business_status"] == "success" else "bad" if result["business_status"] == "failure" else "normal")]
        result["details"] = [{"label": "最近更新工作流程", "result": result["business_label"], "time": taipei_time((run or {}).get("updated_at")), "tone": "good" if result["business_status"] == "success" else "bad" if result["business_status"] == "failure" else "normal"}]
        result["evidence_url"] = f"https://github.com/{OWNER}/{repo_name}/actions"
    elif kind == "vps":
        # A VPS host is considered operational when at least `threshold` of
        # its public endpoints return HTTP 200. This is an HTTP-level threshold.
        vps_config = VPS_ENDPOINTS.get(repo_name, VPS_ENDPOINTS["vps-01"])
        services = vps_config["services"]
        host_label = repo_name.upper()
        checks = []
        for label, url in services:
            check = health_check(url)
            checks.append({"label": label, "url": url, "check": check})
        def endpoint_http_200(check):
            return bool(check and check.get("status") == 200)
        healthy = sum(1 for item in checks if endpoint_http_200(item["check"]))
        failed = sum(1 for item in checks if item["check"] and item["check"].get("status") not in (None, 200))
        unknown = sum(1 for item in checks if not item["check"] or item["check"].get("status") is None)
        total = len(checks)
        threshold = vps_config["threshold"]
        if healthy >= threshold:
            result["business_status"] = "success"
            result["business_label"] = f"{host_label} 正常運作（至少 {threshold}/{total} 個端點 HTTP 200）"
        elif failed:
            result["business_status"] = "failure"
            result["business_label"] = f"{host_label} 異常（{healthy}/{total} 個端點 HTTP 200）"
        else:
            result["business_status"] = "unknown"
            result["business_label"] = f"{host_label} 狀態未確認（{healthy}/{total} 個端點 HTTP 200）"
        result["metrics"] = [
            metric("HTTP 200 端點", f"{healthy}/{total}", "good" if healthy >= threshold else "bad" if failed else "normal"),
            metric("非 200 端點", failed, "bad" if failed else "good"),
            metric("未取得狀態", unknown, "normal" if unknown else "good"),
        ]
        for item in checks:
            check = item["check"]
            if not check:
                detail_result, tone = "未取得檢查結果", "normal"
            elif check.get("status") == 200 and check.get("protected"):
                detail_result, tone = "Cloudflare Access 登入頁可達 · HTTP 200", "good"
            elif check.get("status") == 200:
                detail_result, tone = f"HTTP 200 · {check.get('content_reason') or '端點有回應'}", "good"
            elif check.get("status") is not None:
                detail_result, tone = f"非 HTTP 200 · HTTP {check.get('status')}", "bad"
            else:
                detail_result, tone = format_unknown_health_detail(check), "normal"
            if check and check.get("latency_ms") is not None:
                detail_result += f" · {check['latency_ms']} ms"
            result["details"].append({
                "label": item["label"],
                "result": detail_result,
                "time": "",
                "tone": tone,
            })
        result["evidence_url"] = None
    elif kind == "website":
        health = health_check(profile.get("health_url"))
        service_name = profile.get("service_name") or profile.get("title") or repo_name
        health_path = profile.get("health_path") or "/"
        if health and health.get("ok") is True:
            result["business_status"] = "success"
            result["business_label"] = "Vaultwarden 存活檢查通過" if repo_name == "vaultwarden-service" else f"{service_name} 端點檢查通過"
        elif health and health.get("ok") is False:
            result["business_status"] = "failure"
            result["business_label"] = f"{service_name} 端點異常"
        else:
            result["business_status"] = "unknown"
            result["business_label"] = f"{service_name} 狀態未確認"
        result["metrics"] = [
            metric("檢查端點", health_path),
            metric("HTTP 狀態", str(health.get("status")) if health and health.get("status") is not None else "未取得",
                   "good" if health and health.get("ok") is True else "bad" if health and health.get("ok") is False else "normal"),
            metric("回應時間", f'{health.get("latency_ms")} ms' if health and health.get("latency_ms") is not None else "未取得"),
        ]
        if health:
            result["details"] = [
                {"label": "端點檢查", "result": health.get("content_reason") or "未取得內容判讀",
                 "time": f'HTTP {health.get("status", "未知")}', "tone": "good" if health.get("ok") is True else "bad" if health.get("ok") is False else "normal"},
            ]
        result["evidence_url"] = profile.get("health_url")
    elif kind == "source":
        readme = raw(repo_name, "README.md") or ""
        auto_match = re.search(r"最近自動檢查：\*\*\s*([^（\n]+)", readme)
        content_match = re.search(r"最近內容更新：\*\*\s*([^（\n]+)", readme)
        rows = []
        for line in readme.splitlines():
            if not line.startswith("|") or ("Updated" not in line and "Unchanged" not in line):
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) < 4:
                continue
            name_match = re.search(r"\[([^\]]+)\]", cells[0])
            if name_match:
                rows.append((name_match.group(1), "Updated" if "Updated" in cells[2] else "Unchanged"))
        updated_names = [name for name, state in rows if state == "Updated"]
        unchanged_count = sum(1 for _, state in rows if state == "Unchanged")
        health = health_check(profile.get("health_url"))
        result["business_status"] = "failure" if health and health.get("ok") is False else "success" if health and health.get("ok") is True else "unknown"
        result["business_label"] = "來源網站內容檢查通過" if health and health.get("ok") is True else "來源網站回應異常" if health and health.get("ok") is False else "網站狀態未知（可能受 Access 保護）"
        result["metrics"] = [metric("應用程式數量", len(rows)), metric("本次偵測到的更新", len(updated_names), "good" if updated_names else "normal"),
                             metric("網站 HTTP", str(health["status"]) if health else "未檢查", "good" if health and health.get("ok") is True else "bad" if health and health.get("ok") is False else "normal"),
                             metric("頁面內容", "通過" if health and health.get("ok") is True else "異常" if health and health.get("ok") is False else "未確認", "good" if health and health.get("ok") is True else "bad" if health and health.get("ok") is False else "normal")]
        result["details"] = [{"label": "自動檢查", "result": auto_match.group(1).strip() if auto_match else "README 未提供紀錄", "time": "", "tone": "normal"},
                             {"label": "內容更新", "result": content_match.group(1).strip() if content_match else "README 未提供紀錄", "time": "", "tone": "normal"},
                             {"label": "版本狀態", "result": f"{len(updated_names)} 個應用程式更新、{unchanged_count} 個未變更", "time": "", "tone": "good" if updated_names else "normal"}]
        if updated_names:
            result["details"].append({"label": "已更新的應用程式", "result": "、".join(updated_names[:8]), "time": "", "tone": "good"})
        result["evidence_url"] = f"https://github.com/{OWNER}/{repo_name}/blob/main/README.md"
    elif kind == "deploy":
        status = (run or {}).get("status")
        health = health_check(profile.get("health_url"))
        workflow_ok = status == "success"
        if health and health.get("ok") is False:
            result["business_status"] = "failure"
            result["business_label"] = "網站 HTTP 或頁面內容檢查失敗"
        elif health and health.get("ok") is True and workflow_ok:
            result["business_status"] = "success"
            result["business_label"] = "部署成功、HTTP 與基本頁面內容檢查通過"
        elif health and health.get("protected") and workflow_ok:
            result["business_status"] = "unknown"
            result["business_label"] = "部署成功，但網站受 Access 保護，無法確認頁面內容"
        elif status == "failure":
            result["business_status"] = "failure"
            result["business_label"] = "最近一次部署失敗"
        elif status in ("in_progress", "queued", "waiting", "requested"):
            result["business_status"] = "running"
            result["business_label"] = "部署進行中"
        elif workflow_ok:
            result["business_status"] = "success"
            result["business_label"] = "最近一次部署成功"
        else:
            result["business_status"] = "unknown"
            result["business_label"] = "部署狀態未知"
        result["metrics"] = [metric("部署結果", "成功" if workflow_ok else status or "未知", "good" if workflow_ok else "bad" if status == "failure" else "normal"),
                             metric("分支", (run or {}).get("head_branch") or "－"),
                             metric("網站 HTTP", str(health["status"]) if health else "未設定", "good" if health and health.get("ok") is True else "bad" if health and health.get("ok") is False else "normal"),
                             metric("頁面內容", "通過" if health and health.get("ok") is True else "異常" if health and health.get("ok") is False else "未確認", "good" if health and health.get("ok") is True else "bad" if health and health.get("ok") is False else "normal")]
        result["details"] = [{"label": "最近一次部署", "result": result["business_label"], "time": taipei_time((run or {}).get("updated_at")), "tone": "good" if result["business_status"] == "success" else "bad" if result["business_status"] == "failure" else "normal"}]
        if health:
            result["details"].append({"label": "網站可用性檢查", "result": f"{health['url']} · HTTP {health['status']}", "time": "", "tone": "good" if health.get("ok") is True else "bad" if health.get("ok") is False else "normal"})
            result["details"].append({"label": "頁面內容", "result": health.get("content_reason") or "未取得內容判讀", "time": health.get("title") or "", "tone": "good" if health.get("ok") is True else "bad" if health.get("ok") is False else "normal"})
        result["evidence_url"] = f"https://github.com/{OWNER}/{repo_name}/actions"
    else:
        status = normalize_run_status(run)
        status_labels = {
            "success": "成功", "failure": "失敗", "cancelled": "已取消",
            "in_progress": "執行中", "queued": "排隊中", "requested": "等待中",
            "waiting": "等待中", "timed_out": "逾時", "action_required": "需要處理",
            "skipped": "已略過", "startup_failure": "啟動失敗", "unknown": "狀態未知",
        }
        result["business_status"] = "unknown"
        result["business_label"] = "尚未設定業務狀態判讀"
        result["metrics"] = [metric("工作流程", status_labels.get(status, status or "尚無紀錄")),
                             metric("分支", (run or {}).get("head_branch") or "－")]
        result["details"] = []
    return result

def apply_schedule_freshness(item, now=None):
    """Mark scheduled repositories unhealthy when no recent dispatch/run is visible."""
    max_age = SCHEDULED_RUN_MAX_AGE.get(item.get("name"))
    if max_age is None:
        return item

    stamp = item.get("created_at")
    try:
        started = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        item["status"] = "unknown"
        item["monitor_warning"] = "排程執行時間缺失或格式無效"
        business = item.get("business") or {}
        business["business_status"] = "unknown"
        business["business_label"] = "無法確認排程是否準時執行"
        item["business"] = business
        return item

    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    age_seconds = max(0, int((now_utc.astimezone(timezone.utc) - started.astimezone(timezone.utc)).total_seconds()))
    item["schedule_age_seconds"] = age_seconds
    item["schedule_max_age_seconds"] = max_age
    if age_seconds <= max_age:
        return item

    age_hours = age_seconds / 3600
    limit_hours = max_age / 3600
    age_label = f"{age_hours:.1f} 小時" if age_hours >= 1 else f"{age_seconds // 60} 分鐘"
    limit_label = f"{limit_hours:g} 小時" if limit_hours >= 1 else f"{max_age // 60} 分鐘"
    item["status"] = "failure"
    item["monitor_warning"] = f"最近一次排程執行距今 {age_label}，超過 {limit_label} 門檻"
    business = item.get("business") or {}
    business["business_status"] = "failure"
    business["business_label"] = "排程執行逾期，可能未收到新的觸發"
    business["metrics"] = list(business.get("metrics") or [])
    business["metrics"].append(metric("排程新鮮度", age_label, "bad"))
    item["business"] = business
    return item


def stale_fallback(repo, previous_item, error):
    """Keep a card visible when one repository's status API call temporarily fails."""
    if not previous_item:
        return None
    item = copy.deepcopy(previous_item)
    item["status"] = "unknown"
    item["updated_at"] = datetime.now(timezone.utc).isoformat()
    item["event"] = "monitor-error"
    item["monitor_warning"] = str(error)[:180]
    business = item.get("business") or {}
    business["business_status"] = "unknown"
    business["business_label"] = "暫時無法更新，保留上次資料"
    business["metrics"] = list(business.get("metrics") or [])
    business["metrics"].append(metric("資料更新狀態", "暫時無法更新", "normal"))
    item["business"] = business
    return item

def canonical_payload(payload):
    """Strip volatile per-run values so unchanged status does not churn commits.

    generated_at, synthetic healthcheck probe times, monitor-error times,
    schedule age counters, and age labels change every 10-minute run even
    when nothing substantive changed. The same is true of measured response
    latencies (the ``回應時間`` metric and the ``· N ms`` tail on VPS detail
    results) and of the dashboard's own card, which points at its latest
    completed run and therefore gets a new run URL, timestamps, duration,
    commit message, and event every cycle. The free-game card alternates
    between its ingest and FGC-sync runs the same way, so its run
    identity and detail timestamps are normalised too. Card order is
    presentation derived from updated_at (the self card overtakes other
    cards as its run advances), so repositories are compared sorted by
    name; a pure reorder is not a change. Comparing canonical forms lets
    main() keep the previous file (and its timestamps) in those cases.
    Only the volatile values are normalised: status, business_status,
    business_label, detail results/tones, and non-latency metric values are
    kept verbatim, so crossing a freshness threshold or a run starting to
    fail still counts as a change and is never hidden.
    """
    canonical = copy.deepcopy(payload or {})
    canonical.pop("generated_at", None)
    for item in canonical.get("repositories", []):
        if not isinstance(item, dict):
            continue
        if item.get("event") in ("healthcheck", "monitor-error"):
            item.pop("updated_at", None)
            item.pop("created_at", None)
        if item.get("name") in ("status", "free-game"):
            # The self card always describes the newest completed run of
            # this very workflow, so its run identity changes every cycle
            # even when the outcome is identical. The free-game card
            # alternates between its frequent ingest and FGC-sync runs,
            # flipping workflow/run_url/timestamps the same way. Drop
            # only the run-scoped fields; status/business fields below
            # (including a run starting to fail) still gate the change.
            for field in ("run_url", "created_at", "updated_at",
                          "duration_seconds", "commit_message", "event"):
                item.pop(field, None)
            if item.get("name") == "free-game":
                item.pop("workflow", None)
        item.pop("schedule_age_seconds", None)
        warning = item.get("monitor_warning") or ""
        if "排程執行距今" in warning:
            item.pop("monitor_warning", None)
        business = item.get("business") or {}
        metrics = business.get("metrics")
        if isinstance(metrics, list):
            kept_metrics = []
            for m in metrics:
                if isinstance(m, dict) and m.get("label") == "排程新鮮度":
                    continue
                if isinstance(m, dict) and m.get("label") == "回應時間":
                    # Latency jitters every probe; keep the metric (and a
                    # non-numeric value such as 未取得, which is a real
                    # state change) but normalise the measured number.
                    m = dict(m)
                    if re.fullmatch(r"\d+\s*ms", str(m.get("value", "")).strip()):
                        m["value"] = "<latency> ms"
                kept_metrics.append(m)
            business["metrics"] = kept_metrics
        details = business.get("details")
        if isinstance(details, list):
            for detail in details:
                if not isinstance(detail, dict):
                    continue
                result = detail.get("result")
                if isinstance(result, str):
                    # VPS endpoint details end with the probe latency,
                    # e.g. "HTTP 200 · …檢查通過 · 682 ms". Strip only
                    # that tail so the outcome text still gates changes.
                    detail["result"] = re.sub(r"\s*·\s*\d+\s*ms\s*$", "", result)
                if item.get("name") in ("status", "free-game"):
                    # Detail times here are the latest run/catalog
                    # timestamps; they advance on every routine run even
                    # when results and counts are identical.
                    detail.pop("time", None)
    repositories = canonical.get("repositories")
    if isinstance(repositories, list):
        canonical["repositories"] = sorted(
            repositories,
            key=lambda item: item.get("name", "") if isinstance(item, dict) else "",
        )
    return canonical


def payload_changed(previous_payload, new_payload):
    return canonical_payload(previous_payload) != canonical_payload(new_payload)


def main():
    previous_payload = parse_json(open("status.json", encoding="utf-8").read()) if os.path.exists("status.json") else {}
    previous_items = (previous_payload or {}).get("repositories", [])
    previous_by_name = {
        item.get("name"): item for item in previous_items
        if isinstance(item, dict) and item.get("name")
    }
    results = []
    for repo_name in MONITORED_REPOS:
        full_name = f"{OWNER}/{repo_name}"
        repo = {
            "name": repo_name,
            "full_name": full_name,
            "html_url": f"https://github.com/{full_name}",
            "default_branch": "main",
        }
        try:
            # Fetch only explicitly configured repositories; newly created repos
            # never appear on the dashboard unless added to MONITORED_REPOS.
            repo.update(get_json(f"https://api.github.com/repos/{full_name}"))
            data = get_json(f"https://api.github.com/repos/{full_name}/actions/runs?per_page={100 if repo_name == 'free-game' else 10}")
            runs = data.get("workflow_runs", [])
            if repo_name == "free-game":
                runs = [candidate for candidate in runs if candidate.get("path") in (".github/workflows/ingest.yml", ".github/workflows/fgc-sync.yml")]
            if repo["name"] == "status":
                # The collector sees its own current run as in_progress. Use the latest
                # completed run for its card so the published snapshot does not stay running.
                completed_runs = [
                    candidate for candidate in runs
                    if candidate.get("status") == "completed"
                    and candidate.get("conclusion") not in ("cancelled", "skipped")
                ]
                if completed_runs:
                    # Cancelled maintenance/push runs are not meaningful health results.
                    # Keep real failures visible, but avoid letting a cancelled run mask
                    # the latest completed success or failure.
                    runs = completed_runs
            if not runs:
                fallback = stale_fallback(repo, previous_by_name.get(repo["name"]), "此儲存庫尚無工作流程執行紀錄")
                if fallback:
                    results.append(fallback)
                continue
            run = runs[0]
            duration = None
            if run.get("run_started_at") and run.get("status") == "completed":
                start = datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
                end = datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
                duration = max(0, int((end - start).total_seconds()))
            status = normalize_run_status(run)
            item = {
                "name": repo["name"], "full_name": full_name, "html_url": repo["html_url"],
                "workflow": run.get("name") or run.get("display_title") or "GitHub Actions",
                "status": status, "branch": run.get("head_branch") or repo.get("default_branch"),
                "updated_at": run.get("updated_at") or run.get("created_at"),
                "created_at": run.get("created_at"),
                "event": run.get("event"),
                "commit_message": ((run.get("head_commit") or {}).get("message") or "").splitlines()[0][:180],
                "duration_seconds": duration, "runs_url": repo["html_url"] + "/actions",
                "run_url": run.get("html_url"),
            }
            item["business"] = business_data(repo["name"], item)
            item = apply_schedule_freshness(item)
            results.append(item)
        except urllib.error.HTTPError as exc:
            print(f"Status API error for {full_name}: HTTP {exc.code}")
            fallback = stale_fallback(repo, previous_by_name.get(repo["name"]), f"HTTP {exc.code}")
            if fallback:
                results.append(fallback)
        except Exception as exc:
            print(f"Status API error for {full_name}: {exc}")
            fallback = stale_fallback(repo, previous_by_name.get(repo["name"]), str(exc))
            if fallback:
                results.append(fallback)
    # Synthetic host monitor: not a GitHub repository, but rendered alongside repo cards.
    host_item = {
        "name": "vps-01", "full_name": "VPS-01 · Oracle Cloud Infrastructure",
        "html_url": "https://alist.chi.qzz.io/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "OCI",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查三個公開服務端點",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/status/actions",
        "run_url": f"https://github.com/{OWNER}/status/actions",
    }
    host_item["business"] = business_data("vps-01", host_item)
    host_item["status"] = ("success" if host_item["business"]["business_status"] == "success"
                           else "failure" if host_item["business"]["business_status"] == "failure"
                           else "unknown")
    results.append(host_item)
    # Synthetic host monitor for the second VPS: same structure as VPS-01.
    host_item_2 = {
        "name": "vps-02", "full_name": "VPS-02 · Oracle Cloud Infrastructure",
        "html_url": "https://fgc.chi.qzz.io/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "OCI",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查一個公開服務端點",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/status/actions",
        "run_url": f"https://github.com/{OWNER}/status/actions",
    }
    host_item_2["business"] = business_data("vps-02", host_item_2)
    host_item_2["status"] = ("success" if host_item_2["business"]["business_status"] == "success"
                             else "failure" if host_item_2["business"]["business_status"] == "failure"
                             else "unknown")
    results.append(host_item_2)
    # Vaultwarden is a service endpoint, not necessarily a repository with its own Workflow.
    vault_item = {
        "name": "vaultwarden-service", "full_name": "Vaultwarden · 密碼管理服務",
        "html_url": "https://vault.chi.qzz.io/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "VPS-01",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查 Vaultwarden /alive 存活端點",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/status/actions",
        "run_url": f"https://github.com/{OWNER}/status/actions",
    }
    vault_item["business"] = business_data("vaultwarden-service", vault_item)
    vault_item["status"] = ("success" if vault_item["business"]["business_status"] == "success"
                            else "failure" if vault_item["business"]["business_status"] == "failure"
                            else "unknown")
    results.append(vault_item)
    # Chi Auth is an external authentication endpoint, not necessarily a GitHub Workflow.
    auth_item = {
        "name": "chi-auth-service", "full_name": "Chi Auth · Passkey／SSO 驗證服務",
        "html_url": "https://auth.chi.qzz.io/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "VPS-01",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查 Chi Auth 公開首頁",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/status/actions",
        "run_url": f"https://github.com/{OWNER}/status/actions",
    }
    auth_item["business"] = business_data("chi-auth-service", auth_item)
    auth_item["status"] = ("success" if auth_item["business"]["business_status"] == "success"
                           else "failure" if auth_item["business"]["business_status"] == "failure"
                           else "unknown")
    results.append(auth_item)
    # SubsTracker is a public custom-domain service, monitored independently of GitHub Actions.
    sub_item = {
        "name": "sub-service", "full_name": "SubsTracker · 訂閱管理服務",
        "html_url": "https://sub.chi.qzz.io/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "VPS-01",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查 SubsTracker 公開首頁",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/status/actions",
        "run_url": f"https://github.com/{OWNER}/status/actions",
    }
    sub_item["business"] = business_data("sub-service", sub_item)
    sub_item["status"] = ("success" if sub_item["business"]["business_status"] == "success"
                          else "failure" if sub_item["business"]["business_status"] == "failure"
                          else "unknown")
    results.append(sub_item)
    # Chi's personal homepage is monitored independently of GitHub Actions.
    home_item = {
        "name": "chi-home", "full_name": "Chi 個人主站",
        "html_url": "https://chi.qzz.io/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "Cloudflare Pages",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查 Chi 個人主站首頁",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/status/actions",
        "run_url": f"https://github.com/{OWNER}/status/actions",
    }
    home_item["business"] = business_data("chi-home", home_item)
    home_item["status"] = ("success" if home_item["business"]["business_status"] == "success"
                           else "failure" if home_item["business"]["business_status"] == "failure"
                           else "unknown")
    results.append(home_item)
    # Chi SMS is a Cloudflare Worker service, monitored independently of GitHub Actions.
    sms_item = {
        "name": "sms-service", "full_name": "Chi SMS · SMS 簡訊轉發服務",
        "html_url": "https://sms-forwarder.tsai97216.workers.dev/",
        "workflow": "外部服務探測", "status": "unknown", "branch": "Cloudflare Workers",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "event": "healthcheck", "commit_message": "每 10 分鐘自動更新檢查 Chi SMS 健康端點",
        "duration_seconds": None,
        "runs_url": f"https://github.com/{OWNER}/SMS/actions",
        "run_url": f"https://github.com/{OWNER}/SMS/actions",
    }
    sms_item["business"] = business_data("sms-service", sms_item)
    sms_item["status"] = ("success" if sms_item["business"]["business_status"] == "success"
                          else "failure" if sms_item["business"]["business_status"] == "failure"
                          else "unknown")
    results.append(sms_item)
    def dashboard_priority(item):
        business_status = (item.get("business") or {}).get("business_status")
        workflow_status = item.get("status")
        if (item.get("business") or {}).get("kind") == "vps" and (
            business_status == "failure" or workflow_status in ("failure", "timed_out", "action_required")
        ):
            return -1
        if business_status == "failure" or workflow_status in ("failure", "timed_out", "action_required"):
            return 0
        if business_status == "running" or workflow_status in ("in_progress", "queued", "requested", "waiting"):
            return 1
        if business_status == "unknown" or workflow_status in (None, "unknown"):
            return 2
        return 3

    # Keep priority groups stable while sorting recent activity first inside each group.
    results.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    results.sort(key=dashboard_priority)
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "repository_count": len(results), "repositories": results}
    if previous_payload and not payload_changed(previous_payload, payload):
        # Nothing substantive changed: keep the previous file untouched so
        # the workflow sees no diff and skips commit/deploy churn.
        print(f"No substantive status change for {len(results)} repositories; keeping previous status.json.")
        return
    with open("status.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"Collected workflow and project-specific business status for {len(results)} repositories.")

if __name__ == "__main__":
    main()
