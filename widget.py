#!/usr/bin/env python3
"""AI Token Monitoring  (PySide6)

- 구독 5시간 / 주간 한도 (%)   : 기본은 Claude Code 상태줄 연동(로그인 정보를 읽지 않음), 선택 시 직접 조회(비공식 엔드포인트)
- Claude Code 토큰 소비량      : ~/.claude/projects/**/*.jsonl 을 자동 감지해 실시간 집계
- 현재 시각

실행:  python widget.py            (실제 데이터)
       python widget.py --demo     (디자인 확인용 가짜 데이터)
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import platform
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QColor, QConicalGradient, QDesktopServices, QFont, QFontMetricsF, QIcon,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                           QRadialGradient)
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

import hook as aihook            # Claude Code 상태줄/응답 훅 연동 (hook.py)

# ──────────────────────────────────────────────────────────────
#  설정
# ──────────────────────────────────────────────────────────────
SETTINGS_PATH = Path.home() / ".claude_usage_widget.json"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"   # 비공식: 바뀔 수 있음
APP_TITLE = "AI Token Monitoring"
APP_VERSION = "1.0.0"                      # 빌드 시 태그(v1.0.1 …)로 자동 교체됩니다
CONTACT_EMAIL = "uxbiztech@gmail.com"
STATS_URL = os.environ.get("AITM_STATS_URL", "")   # 익명 '사용 통계(하트비트)' 만 받는 주소 (비어 있으면 그 기능만 꺼짐)
FIREBASE_API_KEY = "AIzaSyApSgCeOx_1GcjTDwWyyNKYOA5SQoY8Ee8"      # 랜딩 사이트와 같은 Firebase 프로젝트 (공개 키, 보안은 Firestore 규칙이 담당)
FIREBASE_PROJECT_ID = "ai-token-monitoring"
UPDATE_CHECK_SEC = 12 * 3600

# 오류 번호: 화면과 문의 메일에 같이 표시됩니다
ERR = {
    "E101": "네트워크 연결 실패",
    "E102": "조회 제한 중",
    "E103": "로그인 만료 · Claude Code를 한 번 실행해 주세요",
    "E104": "응답 형식이 달라졌어요",
    "E105": "서버 응답 오류",
    "E106": "한도 연동 대기 중 · Claude Code를 실행하면 표시돼요",
    "E107": "Claude Code 로그인 정보를 찾지 못했어요",
    "E108": "새 버전 정보를 확인하지 못했어요",
    "E201": "최근 PC의 Claude Code 로그가 없어요",
    "E401": "Claude Code 설정 연동에 실패했어요",
}


def E(code: str, extra: str = "") -> str:
    return f"{ERR.get(code, '알 수 없는 오류')}{(' · ' + extra) if extra else ''} ({code})"
PAGES = ("토큰", "시간대별", "한도 예측", "날짜별", "모델별", "프로젝트별")
PAGE_KEYS = ("tokens", "hourly", "forecast", "daily", "model", "proj")
USAGE_POLL_SEC = 120         # 한도 % 조회 주기 (비공식 엔드포인트라 너무 잦으면 429로 제한됨)
USAGE_CACHE_PATH = Path.home() / ".claude_usage_widget_cache.json"
TOKEN_POLL_SEC = 1           # 로그 스캔 주기(초)
FONT_FAMILIES = ["Segoe UI Variable Display", "Segoe UI", "Malgun Gothic",
                 "Apple SD Gothic Neo", "Inter", "Noto Sans CJK KR"]


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text("utf-8"))
    except Exception:
        return {}


def save_settings(d: dict) -> None:
    try:
        SETTINGS_PATH.write_text(json.dumps(d, ensure_ascii=False), "utf-8")
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────
#  1) 구독 한도 (%)  — Claude Code 로그인 정보 자동 인식
# ──────────────────────────────────────────────────────────────
ACTIVE_DIR: Path | None = None      # 사용자가 고른 계정(설정 폴더). None = 자동


def discover_accounts() -> list[dict]:
    """PC에서 Claude Code 로그인 폴더를 모두 찾는다 (~/.claude, ~/.claude-work 등)."""
    cands = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        cands.append(Path(env))
    cands.append(Path.home() / ".claude")
    cands += sorted(Path.home().glob(".claude-*")) + sorted(Path.home().glob(".claude_*"))
    out, seen = [], set()
    for d in cands:
        try:
            rd = d.resolve()
        except OSError:
            continue
        if rd in seen or not d.is_dir():
            continue
        seen.add(rd)
        if (d / ".credentials.json").exists() or (d / "projects").exists():
            out.append({"dir": d, "email": read_email(d)})
    return out


def read_email(d: Path) -> str | None:
    for f in (d / ".claude.json", Path.home() / ".claude.json" if d == Path.home() / ".claude" else None):
        if f and f.exists():
            try:
                return (json.loads(f.read_text("utf-8")).get("oauthAccount") or {}).get("emailAddress")
            except Exception:
                pass
    return None


def claude_config_dirs() -> list[Path]:
    if ACTIVE_DIR:
        return [ACTIVE_DIR]
    dirs = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        dirs.append(Path(env))
    dirs.append(Path.home() / ".claude")
    dirs.append(Path.home() / ".config" / "claude")
    return dirs[:1] if env else dirs


def check_installed() -> bool:
    fk = os.environ.get("WIDGET_FAKE_CHECK")          # 화면 테스트용
    if fk:
        return fk.split(",")[0] == "1"
    if shutil.which("claude"):
        return True
    for p in (Path.home() / ".local" / "bin" / "claude.exe", Path.home() / ".local" / "bin" / "claude"):
        if p.exists():
            return True
    return any(d.exists() for d in claude_config_dirs())


def check_logged_in() -> bool:
    fk = os.environ.get("WIDGET_FAKE_CHECK")
    if fk:
        return fk.split(",")[1] == "1"
    if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return True
    for d in claude_config_dirs():
        if (d / ".credentials.json").exists():          # 파일이 있는지만 확인 (내용은 열지 않음)
            return True
    if sys.platform == "darwin":
        return (Path.home() / ".claude.json").exists()
    return False


def read_oauth_token() -> tuple[str | None, float | None]:
    """(accessToken, expiresAt[epoch sec]) 를 자동으로 찾는다."""
    env = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    if env:
        return env, None
    for d in claude_config_dirs():
        f = d / ".credentials.json"
        if f.exists():
            try:
                o = json.loads(f.read_text("utf-8")).get("claudeAiOauth") or {}
                if o.get("accessToken"):
                    exp = o.get("expiresAt")
                    return o["accessToken"], (exp / 1000 if exp else None)
            except Exception:
                pass
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["security", "find-generic-password", "-s",
                                "Claude Code-credentials", "-w"],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                o = json.loads(r.stdout).get("claudeAiOauth") or {}
                exp = o.get("expiresAt")
                return o.get("accessToken"), (exp / 1000 if exp else None)
        except Exception:
            pass
    return None, None


def _to_epoch(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e12 else float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _bucket(b):
    if not isinstance(b, dict) or b.get("utilization") is None:
        return None
    return float(b["utilization"]), _to_epoch(b.get("resets_at"))


def read_hook_usage():
    """상태줄 연동 스크립트가 저장한 값 (공식 경로). (결과, 저장시각) 또는 None"""
    for d in claude_config_dirs():
        f = d / "usage_widget_rl.json"
        try:
            j = json.loads(f.read_text("utf-8"))
        except Exception:
            continue
        now = time.time()

        def b(v):
            if not v:
                return None
            r = _to_epoch(v[1])
            return (float(v[0]), r) if (r is None or r > now) else None   # 리셋 지난 값은 버림
        five, week = b(j.get("five")), b(j.get("week"))
        if five or week:
            return {"ok": True, "five": five, "week": week, "src": "hook"}, j.get("ts", 0)
    return None


def fetch_usage_combined(direct: bool = False) -> dict:
    """기본: 상태줄 연동 값(로그인 정보를 읽지 않음). direct=True(사용자가 켠 경우)일 때만 직접 조회를 함께 사용."""
    hook = read_hook_usage()
    if hook and time.time() - hook[1] < 600:
        return hook[0]
    if direct:
        api = fetch_usage()
        if api.get("ok"):
            return api
        return hook[0] if hook else api
    if hook:
        return hook[0]
    return {"ok": False, "error": E("E106"), "code": "E106"}


def fetch_usage() -> dict:
    token, exp = read_oauth_token()
    if not token:
        return {"ok": False, "error": E("E107"), "code": "E107"}
    # 로컬에 저장된 만료 시각(exp)은 단위·시계 오차로 어긋날 수 있어 미리 걸러내지 않고,
    # 실제 서버 응답(401)으로만 만료 여부를 판단합니다.
    req = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "anthropic-beta": "oauth-2025-04-20",
        "Content-Type": "application/json",
        "User-Agent": "claude-usage-widget/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return {"ok": False, "error": E("E103"), "code": "E103"}
        if e.code == 429:
            try:
                ra = int(e.headers.get("Retry-After", ""))
            except Exception:
                ra = 0
            return {"ok": False, "error": E("E102"), "code": "E102", "backoff": max(300, min(ra, 1800)) if ra else 300}
        return {"ok": False, "error": E("E105", f"HTTP {e.code}"), "code": "E105"}
    except Exception:
        return {"ok": False, "error": E("E101"), "code": "E101"}
    five, week = _bucket(data.get("five_hour")), _bucket(data.get("seven_day"))
    if not five and not week:
        return {"ok": False, "error": E("E104"), "code": "E104"}
    return {"ok": True, "five": five, "week": week}


def save_usage_cache(r: dict) -> None:
    """마지막으로 성공한 한도 값을 저장 → 재시작·429 상황에서도 값을 바로 보여줌"""
    try:
        USAGE_CACHE_PATH.write_text(json.dumps({
            "ts": time.time(), "dir": str(ACTIVE_DIR or ""),
            "five": list(r["five"]) if r.get("five") else None,
            "week": list(r["week"]) if r.get("week") else None}), "utf-8")
    except Exception:
        pass


def load_usage_cache():
    """(결과, 저장시각) 또는 None. 6시간 이내, 같은 계정, 리셋 안 지난 값만."""
    try:
        j = json.loads(USAGE_CACHE_PATH.read_text("utf-8"))
        if j.get("dir") != str(ACTIVE_DIR or "") or time.time() - j["ts"] > 6 * 3600:
            return None
        now = time.time()
        def b(v):
            if not v:
                return None
            r = v[1]
            return (float(v[0]), r) if (r is None or r > now) else None
        five, week = b(j.get("five")), b(j.get("week"))
        if five or week:
            return {"ok": True, "five": five, "week": week, "src": "cache"}, j["ts"]
    except Exception:
        pass
    return None


# ──────────────────────────────────────────────────────────────
#  2) Claude Code 토큰 — 로그 파일 자동 감지 · 증분 집계
# ──────────────────────────────────────────────────────────────
def pretty_model(mid) -> str | None:
    """'claude-opus-4-5-20251101' → 'Opus 4.5',  'claude-3-5-sonnet-20241022' → 'Sonnet 3.5'"""
    if not mid or mid.startswith("<"):
        return None
    parts = [p for p in str(mid).lower().replace("_", "-").split("-") if p and p != "claude"]
    nums = [p for p in parts if p.isdigit() and len(p) < 6]          # 날짜(20251101)는 제외
    words = [p for p in parts if not p.isdigit() and p not in ("latest", "preview")]
    if not words:
        return str(mid)
    fam = " ".join(w.capitalize() for w in words)
    return f"{fam} {'.'.join(nums)}" if nums else fam


HISTORY_PATH = Path.home() / ".claude_usage_widget_history.json"


def day_key(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class TokenScanner:
    KEEP_SEC = 30 * 3600
    HIST_DAYS = 45                    # 과거 기록 복원 범위(Claude Code가 보관 중인 만큼만 존재)

    def __init__(self):
        self.lock = threading.Lock()
        self.offsets: dict[str, int] = {}
        self.seen: set[tuple] = set()
        self.events: list[tuple] = []     # (ts, in, out, cache_create, cache_read, model, project)
        self.last_model = (0.0, None)       # (가장 최근 응답 시각, 모델 id)
        self.daily: dict[str, list] = {}    # 이번 실행에서 로그로 계산한 날짜별 합계 [입력, 출력, 캐시생성, 캐시읽기]
        self.stored: dict[str, list] = {}   # 이전 실행에서 저장해 둔 날짜별 합계
        self.backfill_state = "idle"        # idle → running → done
        self._saved_sig = None
        self._last_save = 0.0
        try:
            self.stored = {k: list(map(int, v)) for k, v in json.loads(HISTORY_PATH.read_text("utf-8")).get("days", {}).items()}
        except Exception:
            self.stored = {}

    def _files(self, older=False):
        now = time.time()
        for d in claude_config_dirs():
            root = d / "projects"
            if not root.exists():
                continue
            for f in root.rglob("*.jsonl"):
                try:
                    mt = f.stat().st_mtime
                except OSError:
                    continue
                if older:
                    if now - self.HIST_DAYS * 86400 <= mt < now - self.KEEP_SEC:
                        yield f
                elif mt >= now - self.KEEP_SEC:
                    yield f

    def _ingest(self, line: bytes, fallback_proj: str, keep_event: bool):
        if b'"usage"' not in line:
            return
        try:
            o = json.loads(line)
            m = o.get("message") or {}
            u = m.get("usage")
            if not u or m.get("model") == "<synthetic>":
                return
            ts = _to_epoch(o.get("timestamp"))
            if ts is None:
                return
            mid, rid = m.get("id"), o.get("requestId")
            vals = (u.get("input_tokens", 0) or 0, u.get("output_tokens", 0) or 0,
                    u.get("cache_creation_input_tokens", 0) or 0, u.get("cache_read_input_tokens", 0) or 0)
            with self.lock:
                if mid and rid:
                    k = (mid, rid)
                    if k in self.seen:
                        return
                    self.seen.add(k)
                dd = self.daily.setdefault(day_key(ts), [0, 0, 0, 0])
                for i, v in enumerate(vals):
                    dd[i] += v
                if keep_event:
                    if m.get("model") and ts >= self.last_model[0]:
                        self.last_model = (ts, m.get("model"))
                    cwd = str(o.get("cwd") or "").replace("\\", "/").rstrip("/")
                    proj = cwd.rsplit("/", 1)[-1] if cwd else fallback_proj
                    self.events.append((ts, *vals, pretty_model(m.get("model")) or "기타", proj or "기타"))
        except Exception:
            return

    def _read_new(self, f: Path):
        key = str(f)
        try:
            size = f.stat().st_size
        except OSError:
            return
        off = self.offsets.get(key, 0)
        if size < off:
            off = 0
        if size == off:
            return
        with open(f, "rb") as fh:
            fh.seek(off)
            chunk = fh.read(size - off)
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        self.offsets[key] = off + end + 1
        for line in chunk[:end].split(b"\n"):
            self._ingest(line, f.parent.name, True)

    def _backfill(self):
        """30시간보다 오래된 로그를 한 번 훑어 날짜별 합계에 반영 (백그라운드)"""
        try:
            for f in list(self._files(older=True)):
                try:
                    with open(f, "rb") as fh:
                        for line in fh:
                            self._ingest(line, f.parent.name, False)
                except OSError:
                    continue
        finally:
            self.backfill_state = "done"

    def merged_daily(self) -> dict:
        """저장된 값과 이번에 계산한 값 중 날짜별로 더 큰 쪽을 사용 (로그가 일부 지워져도 기록은 유지)"""
        with self.lock:
            out = {k: list(v) for k, v in self.stored.items()}
            for k, v in self.daily.items():
                if k not in out or sum(v) >= sum(out[k]):
                    out[k] = list(v)
        return out

    def _maybe_save(self, merged: dict):
        now = time.time()
        if now - self._last_save < 30:
            return
        self._last_save = now
        sig = (len(merged), sum(sum(v) for v in merged.values()))
        if sig == self._saved_sig:
            return
        self._saved_sig = sig
        try:
            HISTORY_PATH.write_text(json.dumps({"days": merged}), "utf-8")
        except Exception:
            pass

    def scan(self) -> dict:
        if self.backfill_state == "idle":
            self.backfill_state = "running"
            threading.Thread(target=self._backfill, daemon=True).start()
        for f in self._files():
            self._read_new(f)
        now = time.time()
        cut = now - self.KEEP_SEC
        with self.lock:
            if self.events and self.events[0][0] < cut:
                self.events = [e for e in self.events if e[0] >= cut]
            events = list(self.events)
            last_model = self.last_model
        lt = time.localtime(now)
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        today, h5 = [0] * 4, [0] * 4
        spark = [0] * 60            # 분 단위 (오래된 → 최신), 캐시 읽기 제외 "작업량"
        rate_sum, last_ts = 0, 0
        by_model, by_proj = {}, {}      # 오늘 기준 {이름: [입력, 출력, 캐시생성, 캐시읽기]}
        hourly = [[0, 0, 0, 0] for _ in range(24)]      # 오늘 시간대별
        for ts, i, o, cw, cr, mdl, prj in events:
            last_ts = max(last_ts, ts)
            if ts >= midnight:
                for k, v in enumerate((i, o, cw, cr)):
                    today[k] += v
                    by_model.setdefault(mdl, [0, 0, 0, 0])[k] += v
                    by_proj.setdefault(prj, [0, 0, 0, 0])[k] += v
                    hourly[time.localtime(ts).tm_hour][k] += v
            if ts >= now - 5 * 3600:
                for k, v in enumerate((i, o, cw, cr)):
                    h5[k] += v
            age = now - ts
            if 0 <= age < 3600:
                spark[59 - int(age // 60)] += i + o + cw
            if 0 <= age < 300:
                rate_sum += i + o + cw
        merged = self.merged_daily()
        self._maybe_save(merged)
        keep_from = day_key(now - 35 * 86400)
        daily = {k: v for k, v in merged.items() if k >= keep_from}
        return {"today": today, "h5": h5, "spark": spark,
                "rate": rate_sum / 5.0, "last_ts": last_ts, "found": bool(events),
                "model": pretty_model(last_model[1]), "by_model": by_model, "by_proj": by_proj,
                "daily": daily, "backfill": self.backfill_state, "hourly": hourly}


# ──────────────────────────────────────────────────────────────
#  데모 데이터
# ──────────────────────────────────────────────────────────────
class DemoData:
    def __init__(self):
        r = random.Random(7)
        self.today = [18_400, 212_300, 905_000, 14_820_000]
        self.h5 = [9_100, 96_800, 402_000, 6_240_000]
        _hr = random.Random(5)
        _h = time.localtime().tm_hour
        self.hourly = []
        for h in range(24):
            w = 0 if h > _h else (0 if h < 8 and _hr.random() < .7 else _hr.randint(300_000, 3_200_000))
            self.hourly.append([w // 900, w // 70, w // 18, int(w * .93)])
        _r = random.Random(11)
        self.daily = {}
        for d in range(1, 31):
            k = day_key(time.time() - d * 86400)
            base = 0 if (d % 7 in (3, 4) and _r.random() < .6) else _r.randint(3_000_000, 21_000_000)
            self.daily[k] = [base // 900, base // 70, base // 18, int(base * .93)]
        self.by_model = {"Opus 4.5": [11_200, 140_500, 610_000, 9_900_000], "Sonnet 4.5": [6_000, 61_000, 270_000, 4_300_000],
                         "Haiku 4.5": [1_200, 10_800, 25_000, 620_000]}
        self.by_proj = {"LLM토큰위젯": [9_800, 120_000, 520_000, 8_100_000], "uxbiztech-web": [5_400, 52_000, 260_000, 4_000_000],
                        "wishket-proposal": [2_600, 30_000, 90_000, 1_900_000], "기타": [600, 10_300, 35_000, 820_000]}
        v, self.spark = 1500, []
        for _ in range(60):
            v = max(0, v + r.randint(-1400, 1700))
            self.spark.append(v if r.random() > .12 else 0)
        self.spark[-8:] = [2100, 3400, 2800, 4300, 3900, 5200, 4100, 4700]

    def tokens(self):
        d = random.randint(300, 1800)
        self.today[1] += d; self.h5[1] += d
        self.today[3] += d * 9; self.h5[3] += d * 9
        self.spark = self.spark[1:] + [self.spark[-1]] if random.random() < .03 else self.spark
        self.spark[-1] = max(0, self.spark[-1] + random.randint(-300, 400))
        return {"today": list(self.today), "h5": list(self.h5), "spark": list(self.spark),
                "rate": 3900 + random.randint(-400, 400), "last_ts": time.time(), "found": True,
                "model": "Opus 4.5", "by_model": {k: list(v) for k, v in self.by_model.items()},
                "by_proj": {k: list(v) for k, v in self.by_proj.items()},
                "daily": {**self.daily, day_key(time.time()): list(self.today)}, "backfill": "done",
                "hourly": [list(x) for x in self.hourly]}

    def usage(self):
        now = time.time()
        return {"ok": True, "five": (37.0, now + 2 * 3600 + 14 * 60),
                "week": (64.0, now + 3 * 86400 + 5 * 3600)}


class Bus(QObject):
    usage = Signal(object)
    tokens = Signal(object)
    update = Signal(object)          # 새 버전 확인 결과
    error = Signal(object)           # 예기치 않은 오류 (스레드에서도 안전하게 전달)


# ──────────────────────────────────────────────────────────────
#  UI
# ──────────────────────────────────────────────────────────────
def mkfont(px: float, weight=QFont.Weight.Normal, spacing: float = 0) -> QFont:
    f = QFont()
    f.setFamilies(FONT_FAMILIES)
    f.setPixelSize(int(px))
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


def C(hexs: str, a: int = 255) -> QColor:
    c = QColor(hexs)
    c.setAlpha(a)
    return c


def compact(n: float) -> str:
    n = float(n)
    if n >= 1e9:
        return f"{n / 1e9:.2f}B"
    if n >= 1e6:
        return f"{n / 1e6:.2f}M"
    if n >= 1e3:
        return f"{n / 1e3:.1f}K"
    return f"{int(n)}"


def fmt_reset(epoch: float | None) -> str:
    if not epoch:
        return "초기화 시각 알 수 없음"
    s = int(epoch - time.time())
    if s <= 60:
        return "곧 초기화"
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    if d:
        return f"{d}일 {h}시간 후 초기화"
    if h:
        return f"{h}시간 {m}분 후 초기화"
    return f"{m}분 후 초기화"


def fmt_reset_abs(epoch: float | None) -> str:
    """'12월16일 16:00' 처럼 절대 날짜·시각으로 표시 (주간 한도처럼 기간이 긴 경우용)."""
    if not epoch:
        return "초기화 시각 알 수 없음"
    if epoch - time.time() <= 60:
        return "곧 초기화"
    lt = datetime.fromtimestamp(epoch)
    return f"{lt.month}월{lt.day}일 {lt.hour:02d}:{lt.minute:02d}"


HOME_URL = "https://uxbiztech.com"
GITHUB_REPO = "uxbiztech/ai-token-monitoring-releases"      # 배포 저장소 — 배너 다운로드 수와 새 버전 확인에 사용
DL_REFRESH_SEC = 6 * 3600
LOGO_B64 = "iVBORw0KGgoAAAANSUhEUgAAALkAAABICAYAAACqY1TgAAALp0lEQVR42u2de6wcVR3HP7+Z3d5e7JWHKKAp4RGKqfIWQRTwBchLHuXCbRtCMGBjNJhAjDExaYqJGAkkJJj4D0aQdxEQggJVoBgMGhBCJCBYNBBQwQItBezdnfn5x/wOna47Z2dmt9zd7fkmJ3v3ZufMmXO+53d+r3MGAgICAgICAgICAgICAgICAgICAgJGGwqiIKEnAsaP3NPEupJoK7JPT8ehZwLGhuBb/t5nR/3GATsHyR5QB0NJFF1JJKtIdfmiLxHFF5HoZxBiInmWlGvkhmd+5sguoGEYA0aK5O8RfGb/K5iILwYg0YzKsWRlNrmPCZ1m4V/fZhUaiB7gQzRsKoqsItVli6fZoXExrTShlbRJVVFV2mnC5vYsk40TeJfLZBUp08P1DAFBkvtJrghnL27SSJ+iGe1HO1Ug/j9ni5AAkMpiuemZ5530D8MZMNSSXKeJRVDmtQ8ilv1opXQheDYxU4Vm3KDROF1VY464qqmqcbfS/8TTaI6K9NuWbSOI5r4NVdEYummXyi40JSJRv2SORHn15XkikgAJfHvbLHUiQ7NCVG2LqoqI6AAJLsPUH6NH8tVmPDYaL5IkLYRiKRzFMZs2CRf+cInes2Jv2q0GjWZ+MFN7tnUicmnNwVRVnQKuB6YyZ877ot4ltoJdKyLX2mqUWnuuAA7J/cZ3/RoRuUxVo0EQU1VjEUlU9SLg9JJteEJELhn0ZBttnXwlEatQZvZ/kIn4WGaTFiLNrQkeQdKGySn46e+hOdmr2kUi8nyVwc6RfBfg33MkDH4kIt9T1YaRPFXVR4EjSl6/CdhLRNb3S7Kc6rQD8ALwkZKX/lFEjhzURBsL74rNOiWSS0gVGlET1RZoppLEDVCFN16DpZdAczIlabeBbmWzSfSz+nhWBd40ydS2z21dNtvnuwXETYDZHnXMAguAabuuX9sktklyihG8zP0Ta28wPLci+CpSXUkkNz77OK3kHOAV5jeaNOOYZhSzcT2kCVxwKXx5BtI0Im40TNJ2lqY93zlmACV1B3iOSlQwXmWvB7jApHDS59A4KXxhxT6JAsl9RL/5uVv5b+tgkvQ7JHo/rWQtZ3yzzY/vgSXfymRsFPV6NgUOBD5l6sf2kvcS27MfBhzVz7M7VUNVFwPHWr0hf2jQuSvW2YeqaltVE03aWhIt+7zS6mhU0UFVdWdVXa+qqaom9ukrZdCrjln7XOna7FxxqvqA1dGu8Ow/d4ZjTZI37PPyjnp9cO17wE2UIMm7SfTVJAqiv75qQkFI2ytIk5g0SYniqs+3RFUnRaTdzf/cA00z0CP79JWyxr6vuPvFA5DmAKer6m7mGYlqeJnaqroAWDbsnBkdP3lnCFRks3XyqTU6OTJ9ck/g86p6r/0vqWB4rjej00daBSaB+SXq22htctcVud/eGYDnLAF2BGaAq3L9UWWitK3vP9rDbRhIXlcaqWoCHAfsUbOTHaGWichvVLVM0MX9aANwcE6/lwIiJMB3rbS79Ku7dgOZn3tDj4kgzrtikjTq00X8NVW9uoYB2mlwjiSGneRqRtNyG3z1EAMPCQU4SVU/VMVvbL/ZUHJpf6fsyiAib72P6mhqxvfRIvKQC+pUMDg/CRw9ygZnNLyaiorpkbsDx/fQU306sVu2dwFONp08rtKOHqVZsc6mXRf1qntAXemk8ddrcuN8E4YJhAStbeEGA/gqWVg96UJkN4BPA2tM2vgGY5lJ57RCvoj6ilttKJ/TvtV1PeoeaD+q6sfKGKA5g3MKWDqqBucokNwRcVmJ39wOXOmR5k6nPlZV97JlONqO0qnbwAeA5SXHPS9gnC0USD7odE4j4iLgKI8+6Np/H7DWPBdxF6nqVJb5wJJRl0x9jPP5qtosoXo44XFByCff9u2aNr9xUjAQEfB34M8i8m4PlcVJ+ZkBhbqH+ASPQgP048AXfRHQnIA5sIfBqYHk/SGxQTjH004nbe42ggPc6jFCnYQ/FDjIBjrajnZ7dRqgWsLgjD3CQALJ+8tbVuBw4AAbjMjT9l/m/reGLHgTewItkQVHxk1lcc/7AvCfLkR2fXJikV2SMzg/2KOP3gBeHBWJHg2xJJrJEbNIVVkHPGout4aIvAHc71FZ3POeparzbMUYl/NbnKR+ymyUTi+SU9EmgXMLxj9vcO7exeBMrN41wJMd9w0kr5grsQNwZklVZdYNjhF2tUdlcbrpvhYc0TE0QBW4tqAP3LOep6oTXSZ5mQinANeNkk0zbAPsNvB+AViYk9i9VBUFEiPt74BXPSpLGdfkKGMKeBD4Z5dclfwkPz7flzmD8yDgs10MTvf9NZPkCwLJ62/WVSNgUdDGEf9vwJ9sUrg9kLGIbATu9agsbuBOVdUdLTgyTkfOTYhIOycA0i6SXoEVHUEs6WFwuu932uo5P5C8fhh/V+AkTxjfDdpdTlXJRQelQ2WJPGH+DwNfqRrmHyHd/PoC95/7fpyq7mfS221S9hmcca7ekdDFh1GSu048GdipIIyf/93tXax7p7KszS3XWqC3KrC8aph/hEj+GPCE9WHaRSrPA85jS848ZLvwd+ticLpMzr8Afwgk739wlpdIm10HPOYCGrmDbMS8JpvMw4BHZRHgi5bPMXZhfss0LJK67lnPNSN/Fn+E011/o6lChIhn/TD+3sAxHt/4e0uxiGwWkcRKmiuzJp2v8dSTz+c4Y4zD/LeRbb5odKxobuPInrYhQlX1sB4G52ayYBshn7y/vOezgImCjQd5VeVMVT3Gs7vGLcE+F6FThZYCV49bmF9VmyLykqquIfN7JwWbOVaIyC2qer71VWffO0N/rYiss3hEO5CcWmF8KRGJdMQ8YIA72j+tqp8Qkafn+hCcQWss1qfXAad1sW+cwPicqh5ltlDx+ZNZPSO54kVDoqoo2bawQ3pI37x0KXNQT5kj2RrA2WOosjgj/D7gZSNvN3di03T3PbvkpOR94/d4bJxA8pJtmMm598pcU/aAnTL3PrtkCuqIaSzaEJG3KfaZO0LvXcAF1x+/EpE3zdDXQPLqZ+wlFmKeizzvfArqkWN4AJH28JnTwx0YdfjGCfnkNe5vS+oxwD6eMD65CGadklbYgSTj5EY0QfI4xT5zX35QBDwDPOIiy4Hk9bGsRIBBBnyuYGcfnKaqC2oeQDTMiM2YvqFiEMf97ibzpsRzefzySHpXcmH8nchOS8WzA0XITpd9okbarpIlJC0skNROZdmDLNR9Z+5QHcYoAroa+AHZ8ctlzlqPgRZwy6hFOIfJhegODjoR2JXig4OcB+QnIvL9mhPqFODuXMTUdwDRHVrmBKLRUVlS82C9pKq/JQv+JD3G3oX1HxaR50bdtRrN6YtTsuVveQ+L3Vn0d1j4vlnhnTWxhesfJjtMvyiXxYX5T8idGzhOKkuU85mXPbdRgF+Mg2s1muMw/kKy3HHxGD9Cdq7Kk0bQdkcY31eSTJjJRrbslkk8mYlTFjhhzDIT8z7zVwp85p2+8ddt9WPUXavRHN/3DNMR2x41ArIc5qSm8eMif7d5JlMeS0ddB+2Wo28+800U+8w7feN3icjruT23geQ1Xv4EWaQx8UQw3WDc0cemWSfFHgL+5VaDgnu1gSNVdd8amYmDisL2e4+0hM88zY1DZ9GSvvG0T9ft+JLcSQZVPZws6y0my23u5vprAM8BTzpvTE0pFtshm/fn6i2633y27HGs0j+TVsdEQb0xWZ58P7r+Ak9/uf8t8PjMI7I886c9fdAE/gE83KPPa7dle/KuLCLbi+jzqsTAzW73Sj+S0FSWa8hciYln15EAUxUOIHKS71nP8ziX3VvmlqsbuXyELHW22z3ee62gZ9VzbtvLyba5ddbjvt8iIq2CPh9UWwICAkb+PZ4mKeX9fCtyhXtWPlW2bN39PEtZG6HXPcrUM4g6hu2N1gEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQHV8D/mYtu0NRrHwwAAAABJRU5ErkJggg=="      # 회사 로고 (배경 투명 PNG)
WEEK = "월화수목금토일"
CORAL = "#D97757"
M = 22                       # 그림자 여백
CW, CH = 340, 650            # 카드 크기 (펼친 상태)
CH_COLLAPSED = 244           # 접은 상태: 시계 + 토글 + 띠광고만


# ──────────────────────────────────────────────────────────────
#  익명 통계(하트비트, STATS_URL 있어야 동작) · 오류 보고(Firebase, 항상 가능) · 새 버전 확인  (모두 사용자가 선택)
# ──────────────────────────────────────────────────────────────
def os_label() -> str:
    try:
        return f"{platform.system()} {platform.release()}"
    except Exception:
        return "unknown"


def sanitize(text: str, limit: int = 300) -> str:
    """오류 메시지에서 경로·사용자 이름·이메일·토큰처럼 보이는 문자열을 지운다."""
    t = str(text or "")
    for h in {str(Path.home()), os.environ.get("USERPROFILE", ""), os.environ.get("USERNAME", ""), os.environ.get("USER", "")}:
        if h and len(h) > 2:
            t = t.replace(h, "<user>")
    t = re.sub(r"[A-Za-z]:\\[^\s\"']+", "<path>", t)
    t = re.sub(r"(?:/[\w.\-]+){2,}", "<path>", t)
    t = re.sub(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+", "<email>", t)
    t = re.sub(r"[A-Za-z0-9_\-]{24,}", "<redacted>", t)
    return t[:limit]


def stats_payload(settings: dict, kind: str, **extra) -> dict:
    d = {"t": kind, "id": settings.get("install_id", ""), "v": APP_VERSION, "os": os_label()}
    d.update(extra)
    return d


def post_json(obj: dict) -> bool:
    if not STATS_URL:
        return False
    try:
        rq = urllib.request.Request(STATS_URL, data=json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                                    headers={"Content-Type": "application/json", "User-Agent": f"aitm/{APP_VERSION}"})
        with urllib.request.urlopen(rq, timeout=8):
            return True
    except Exception:
        return False


def post_error_report(code: str, detail: str) -> bool:
    """오류 내용을 Firebase(Firestore)의 error_reports 컬렉션으로 전송.
    사이트와 같은 프로젝트를 쓰지만, 로그인 없이 익명 인증만 받아서 '쓰기 전용'으로 보냄 (읽기는 Firestore 규칙으로 막아둠).
    detail 은 호출 전에 sanitize() 를 거쳐 경로·이메일 등은 이미 지워진 상태여야 함."""
    try:
        auth_rq = urllib.request.Request(
            f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={FIREBASE_API_KEY}",
            data=json.dumps({"returnSecureToken": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(auth_rq, timeout=8) as r:
            token = json.loads(r.read().decode("utf-8")).get("idToken")
        if not token:
            return False
        doc = {"fields": {
            "code": {"stringValue": str(code)[:40]},
            "detail": {"stringValue": str(detail)[:1500]},
            "version": {"stringValue": APP_VERSION},
            "os": {"stringValue": os_label()},
            "ts": {"integerValue": str(int(time.time()))},
        }}
        fs_rq = urllib.request.Request(
            f"https://firestore.googleapis.com/v1/projects/{FIREBASE_PROJECT_ID}/databases/(default)/documents/error_reports",
            data=json.dumps(doc).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(fs_rq, timeout=8):
            return True
    except Exception:
        return False


def parse_ver(v) -> tuple:
    try:
        return tuple(int(x) for x in re.findall(r"\d+", str(v))[:4])
    except Exception:
        return ()


def _http_get(url: str, timeout: int = 10) -> str | None:
    try:
        rq = urllib.request.Request(url, headers={"User-Agent": f"aitm/{APP_VERSION}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return None


def fetch_update_info() -> dict:
    """{'ok': bool, 'latest': '1.0.3'|None, 'url':..., 'notes':..., 'min': '1.0.2'|None}  — 새 버전/긴급 차단 최소 버전"""
    if not GITHUB_REPO:
        return {"ok": False}
    raw = _http_get(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest")
    info = {"ok": False, "latest": None, "url": f"https://github.com/{GITHUB_REPO}/releases/latest", "notes": "", "min": None}
    if raw:
        try:
            j = json.loads(raw)
            info.update(ok=True, latest=str(j.get("tag_name", "")).lstrip("vV") or None,
                        url=j.get("html_url") or info["url"], notes=str(j.get("body") or "")[:400])
        except Exception:
            pass
    mv = _http_get(f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/min_version.txt")   # 없으면 긴급 차단 꺼짐
    if mv and parse_ver(mv.strip()):
        info["min"] = mv.strip().splitlines()[0].strip()
        info["ok"] = True
    return info


def error_code_for(exc_type, tb) -> str:
    """예기치 않은 오류에 번호를 붙임: E900-XXXX (같은 오류는 같은 번호)"""
    try:
        fr = traceback.extract_tb(tb)[-1]
        key = f"{getattr(exc_type, '__name__', exc_type)}:{fr.name}:{fr.lineno}"
    except Exception:
        key = str(exc_type)
    return "E900-" + hashlib.sha1(key.encode()).hexdigest()[:4].upper()


def contact_mailto(code: str, detail: str = "") -> QUrl:
    body = f"오류 번호: {code}\n버전: {APP_VERSION}\n운영체제: {os_label()}\n{detail}\n\n(상황을 간단히 적어 주세요)"
    return QUrl(f"mailto:{CONTACT_EMAIL}?subject=" + urllib.parse.quote(f"[{APP_TITLE}] {code}") + "&body=" + urllib.parse.quote(body))


DIALOG_QSS = ("QMessageBox,QDialog{background:#1c1b21}QLabel{color:#eee;font-size:13px}QCheckBox{color:#eee;font-size:13px;spacing:8px}"
              "QPushButton{background:#2a2830;color:#eee;border:1px solid #3a3a42;border-radius:7px;padding:7px 16px;font-size:13px}"
              "QPushButton:hover{background:#3a2a24}QPushButton:default{background:#D4613C;border:1px solid #F0936B;color:#fff}"
              "QTextEdit{background:#141318;color:#cfcfd6;border:1px solid #333}")


def _front(w) -> None:
    """메인 창이 '항상 위'(Qt.Tool+StaysOnTop)라서 생기는 문제: 팝업/대화상자가 메인 창 뒤로 숨는 걸 막기 위해
    팝업도 똑같이 맨 위로 올려줍니다. 호출 쪽에서 dlg/box 를 만든 직후, .exec()/.show() 전에 호출하세요."""
    w.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)



# ──────────────────────────────────────────────────────────────
#  마스코트 (로봇): 토큰 없음=쿨쿨 / 조금=어슬렁 / 많이=코딩
# ──────────────────────────────────────────────────────────────
_NP = Qt.PenStyle.NoPen
_NB = Qt.BrushStyle.NoBrush
MASCOT_SCALE = 0.5              # 로봇 크기 (1.0 = 처음 시안)
MASCOT_BUSY_RATE = 800          # 분당 토큰이 이 이상이면 '열심히 코딩' (그 아래는 어슬렁)


def _pen(col, w):
    return QPen(col, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _m_shadow(p, fx, gy, w=12):
    p.setPen(_NP); p.setBrush(C("#000000", 55)); p.drawEllipse(QPointF(fx, gy + 0.5), w, 2.4)

def _m_keyboard(p, fx, gy, ph, kb=1.0):
    p.save(); p.translate(fx, gy); p.scale(kb, kb); p.translate(-fx, -gy)
    p.setPen(_NP); p.setBrush(C("#3A3F4B")); p.drawRoundedRect(QRectF(fx - 12, gy - 3.6, 24, 4.2), 1.6, 1.6)
    for j in range(6):
        on = (int(ph * 1.7) + j * 3) % 5 == 0
        p.setBrush(C("#7FF0C8") if on else C("#69707F"))
        p.drawRoundedRect(QRectF(fx - 10.5 + j * 3.6, gy - 2.8, 2.4, 1.4), 0.5, 0.5)
    p.restore()

def _m_zzz(p, fx, gy, t, mkfont, dx=8, dy=20):
    for j in range(3):
        f = ((t * 0.5) + j / 3.0) % 1.0
        p.setPen(C("#FFC2A8", int(220 * (1 - f))))
        p.setFont(mkfont(7 + 4 * f, QFont.Weight.DemiBold))
        p.drawText(QPointF(fx + dx + f * 8, gy - dy - f * 12), "z")

def _m_sparks(p, fx, gy, t, sp):
    p.setPen(_NP)
    for j in range(3):
        f = (t * (sp * 0.35) + j / 3.0) % 1.0
        p.setBrush(C("#FFD65C", int(230 * (1 - f))))
        p.drawEllipse(QPointF(fx - 13 + j * 13 + math.sin(t * 7 + j * 2) * 1.5, gy - 8 - f * 20), 1.3, 1.3)

def _m_typing(live, rate, t):
    sp = 6.0 + 7.0 * min(1.0, math.log10(1 + max(0.0, rate)) / math.log10(30000))
    ph = t * sp
    return sp, ph, math.sin(ph * math.pi)

def code_glyphs(p, fx, gy, t, sp, mkfont):
    """코딩할 때 머리 위로 떠오르는 코드 기호"""
    G = ["{ }", "</>", "=>", "( )", "//", "[ ]"]
    for j in range(3):
        f = (t * (sp * 0.12) + j / 3.0) % 1.0
        k = int(t * (sp * 0.12) + j / 3.0) + j * 2
        p.setPen(C("#7FF0C8", int(235 * (1 - f))))
        p.setFont(mkfont(8.4, QFont.Weight.Bold))
        p.drawText(QPointF(fx - 14 + j * 11 + math.sin(t * 3 + j) * 1.5, gy - 30 - f * 12), G[k % len(G)])


# ───────────── 로봇 ─────────────
def draw_rb(p, fx, gy, live, rate, now, mkfont, walk=False, kb=1.0, odo=0.0):
    t = now
    BODY, BODY_D, ACC = QColor("#C9D6EE"), QColor("#9FB2D4"), QColor("#FF9D78")
    p.save(); p.setRenderHint(QPainter.RenderHint.Antialiasing); p.setPen(_NP)
    if live:
        sp, ph, tap = _m_typing(live, rate, t); tap = 0.0 if walk else tap; bob = 0.4 * abs(math.sin(ph * math.pi * 0.5))
        _m_shadow(p, fx, gy)
        p.setBrush(BODY_D); p.drawRoundedRect(QRectF(fx - 7.5, gy - 11.5, 15, 10), 3.5, 3.5)            # 몸통
        p.setBrush(C("#2B3350")); p.drawRoundedRect(QRectF(fx - 3.6, gy - 9.2, 7.2, 4.4), 1.6, 1.6)
        blink = 0.5 + 0.5 * math.sin(t * 6)
        p.setBrush(C("#7FF0C8", int(120 + 135 * blink))); p.drawEllipse(QPointF(fx, gy - 7), 1.2, 1.2)  # 가슴 LED
        if not walk and kb > 0.02: _m_keyboard(p, fx, gy, ph, kb)
        for sgn in (-1, 1):                                                                              # 팔
            dn = max(0.0, tap * sgn)
            p.setBrush(BODY); p.drawEllipse(QPointF(fx + sgn * 6.6, gy - 5.4 + dn * 2.0), 2.4, 2.2)
        hy = gy - 20 + bob
        p.setPen(_pen(BODY_D, 1.2)); p.drawLine(QPointF(fx, hy - 8), QPointF(fx, hy - 11.5)); p.setPen(_NP)   # 안테나
        p.setBrush(C("#FF7A7A") if int(t * 3) % 2 == 0 else C("#FFC2A8")); p.drawEllipse(QPointF(fx, hy - 12.2), 1.8, 1.8)
        p.setBrush(ACC)
        for sgn in (-1, 1): p.drawRoundedRect(QRectF(fx + sgn * 10.4 - 1.4, hy - 2.4, 2.8, 5.2), 1.2, 1.2)  # 귀 부품
        p.setBrush(BODY); p.drawRoundedRect(QRectF(fx - 9.5, hy - 8, 19, 15.5), 5.5, 5.5)
        p.setBrush(C("#2B3350")); p.drawRoundedRect(QRectF(fx - 7.4, hy - 5.8, 14.8, 10.2), 3.6, 3.6)
        scan = math.sin(t * 3.2) * 1.2
        for sgn in (-1, 1):
            p.setBrush(C("#7FF0C8")); p.drawEllipse(QPointF(fx + sgn * 3.3 + scan, hy - 1.2), 1.7, 2.1)
        p.setPen(_pen(C("#7FF0C8"), 0.9)); p.setBrush(_NB)
        m = QPainterPath(QPointF(fx - 1.7, hy + 2.2)); m.quadTo(QPointF(fx, hy + 3.4), QPointF(fx + 1.7, hy + 2.2)); p.drawPath(m)
        p.setPen(_NP); p.setBrush(C("#FF8FA0", 110))
        for sgn in (-1, 1): p.drawEllipse(QPointF(fx + sgn * 6.2, hy + 2.6), 1.5, 1.0)
        if not walk: code_glyphs(p, fx, gy, t, sp, mkfont)
    else:
        br = math.sin(t * 1.4)
        _m_shadow(p, fx, gy, 12)
        p.setBrush(BODY_D); p.drawRoundedRect(QRectF(fx - 8, gy - 9.5, 16, 9), 3.5, 3.5)
        p.setBrush(C("#2B3350")); p.drawRoundedRect(QRectF(fx - 3.6, gy - 7.4, 7.2, 4), 1.6, 1.6)
        p.setBrush(C("#7FF0C8", int(60 + 50 * (0.5 + 0.5 * br)))); p.drawEllipse(QPointF(fx, gy - 5.4), 1.0, 1.0)
        p.save(); p.translate(fx + 1, gy - 9); p.rotate(-7)                                              # 고개를 떨굼
        hy = 0.3 * br - 6
        p.setPen(_pen(BODY_D, 1.2)); p.drawLine(QPointF(0, hy - 8), QPointF(2, hy - 10)); p.setPen(_NP)
        p.setBrush(C("#9FB2D4")); p.drawEllipse(QPointF(2, hy - 10.8), 1.6, 1.6)
        p.setBrush(ACC)
        for sgn in (-1, 1): p.drawRoundedRect(QRectF(sgn * 10.4 - 1.4, hy - 2.4, 2.8, 5.2), 1.2, 1.2)
        p.setBrush(BODY); p.drawRoundedRect(QRectF(-9.5, hy - 8, 19, 15.5), 5.5, 5.5)
        p.setBrush(C("#2B3350")); p.drawRoundedRect(QRectF(-7.4, hy - 5.8, 14.8, 10.2), 3.6, 3.6)
        p.setPen(_pen(C("#7FF0C8", 170), 1.0))
        for sgn in (-1, 1): p.drawLine(QPointF(sgn * 3.3 - 1.5, hy - 0.8), QPointF(sgn * 3.3 + 1.5, hy - 0.8))
        p.restore()
        p.setPen(_NP); p.setBrush(BODY); p.drawEllipse(QPointF(fx - 6.5, gy - 2), 2.4, 2.0); p.drawEllipse(QPointF(fx + 8.5, gy - 2), 2.4, 2.0)
        _m_zzz(p, fx, gy, t, mkfont, 9, 22)
    p.restore()

SPOTS = [-22, 10, -8, 22, -16, 14, -2, 20, -20, 6]


class Roamer:
    """level 0: 토큰 없음 → 제자리에서 잠 / 1: 조금 씀 → 어슬렁어슬렁 / 2: 많이 씀 → 걸어 다니며 그 캐릭터의 일을 함"""
    def __init__(self, seed=0, period=1.6, sc=1.0):
        self.x = 0.0; self.state = "sleep"; self.face = 1; self.tin = 0.0; self.dur = 2.0
        self.target = 0.0; self.i = seed; self.step = 0.0; self.odo = 0.0; self.period = period; self.sc = sc

    def pick(self):
        for _ in range(len(SPOTS)):
            self.i += 1
            t = SPOTS[self.i % len(SPOTS)] * self.sc
            if abs(t - self.x) >= 9 * self.sc:
                return t
        return 0.0

    def _go(self):
        self.state = "walk"; self.target = self.pick()

    def update(self, dt, level, rate):
        inten = min(1.0, math.log10(1 + max(0.0, rate)) / math.log10(30000))
        if level == 0:
            if self.state in ("walk", "stand", "act"):
                self.state = "home"; self.target = 0.0
        else:
            if self.state in ("sleep", "home"):
                self._go()
            elif self.state == "act" and level == 1:
                self.state = "stand"; self.tin = 0.0; self.dur = 0.4
            elif self.state == "stand" and level == 2:
                self.state = "act"; self.tin = 0.0; self.dur = self.period * (2 + self.i % 2)
        if self.state in ("walk", "home"):
            v = (11 + 3 * inten) if (self.state == "walk" and level == 1) else ((22 + 22 * inten) if self.state == "walk" else 34)
            v *= self.sc
            d = self.target - self.x
            if abs(d) <= v * dt:
                self.odo += abs(d); self.x = self.target
                if self.state == "walk":
                    if level == 2:
                        self.state = "act"; self.tin = 0.0; self.dur = self.period * (2 + self.i % 2)
                    else:
                        self.state = "stand"; self.tin = 0.0; self.dur = 0.8 + 0.6 * ((self.i * 5) % 3)
                else:
                    self.state = "sleep"
            else:
                mv = v * dt * (1 if d > 0 else -1)
                self.x += mv; self.odo += abs(mv); self.face = 1 if d > 0 else -1; self.step += dt * v / (7.5 * self.sc)
        elif self.state in ("stand", "act"):
            self.tin += dt
            if self.tin >= self.dur:
                self._go()

    def pose(self):
        kb = 0.0
        if self.state == "act":
            kb = max(0.0, min(1.0, self.tin / 0.3, (self.dur - self.tin) / 0.25))
        return {"x": self.x, "mode": self.state if self.state != "home" else "walk", "face": self.face,
                "step": self.step, "kb": kb, "odo": self.odo, "ta": self.tin}


def draw_robot_mascot(p, fx0, gy, pose, rate, now, scale):
    fx = fx0 + pose["x"]; mode = pose["mode"]
    p.save()
    p.translate(fx0, gy); p.scale(scale, scale); p.translate(-fx0, -gy)
    if mode == "sleep":
        draw_rb(p, fx, gy, False, rate, now, mkfont)
    elif mode == "stand":
        draw_rb(p, fx, gy, True, rate, now, mkfont, walk=True, kb=0.0)
    elif mode == "act":
        draw_rb(p, fx, gy, True, rate, now, mkfont, walk=False, kb=pose["kb"])
    else:
        face, st = pose["face"], pose["step"]
        sw = math.sin(st * math.pi)
        p.translate(fx, 0); p.scale(face, 1); p.translate(-fx, 0)
        p.translate(fx, gy); p.rotate(4 + sw * 6); p.translate(0, -abs(sw) * 1.8); p.translate(-fx, -gy)
        draw_rb(p, fx, gy, True, rate, now, mkfont, walk=True, kb=0.0)
        _m_feet(p, fx, gy, st)
    p.restore()


def _m_feet(p, fx, gy, st):
    p.setPen(_NP); p.setBrush(QColor("#9FB2D4"))
    for sgn in (-1, 1):
        lift = max(0.0, math.sin(st * math.pi + (0 if sgn > 0 else math.pi))) * 1.8
        p.drawEllipse(QPointF(fx + sgn * 3.8, gy - 0.9 - lift), 2.6, 1.5)


class ClaudeWidget(QWidget):
    def __init__(self, demo=False):
        super().__init__()
        self.demo_mode = demo
        self.settings = load_settings()
        self.setWindowTitle(APP_TITLE)
        global ACTIVE_DIR
        sd = self.settings.get("config_dir")
        ACTIVE_DIR = Path(sd) if sd and Path(sd).is_dir() else None
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.settings.get("topmost", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.collapsed = bool(self.settings.get("collapsed", False))
        self.consented = bool(self.settings.get("consented", False))   # setFixedSize→ch()→active() 가 먼저 호출되므로 여기서 미리 정의
        self.page = 0                                # 앞면 카드
        self.flip = None                             # 카드 넘김 애니메이션 {dir, t}
        self.hist_range = int(self.settings.get("hist_range", 7))
        self.hist_sel = None                         # 날짜별 페이지에서 선택한 날짜 (None=오늘)
        self.hour_sel = None                         # 시간대별 페이지에서 선택한 시각 (None=지금)
        self._rb = Roamer(seed=0, period=1.6, sc=1.0 / MASCOT_SCALE)
        self._rb_last = None
        self.work_until_u = 0.0                      # 한도 %가 오른 것으로 감지된 '일하는 중' 유지 시각
        self._hk = (0.0, None)                       # (마지막 조회 시각, 훅 상태)
        self.work_until = 0.0                        # 토큰 증가가 감지된 뒤 일하는 모습을 유지할 시각
        self._prev_total = None
        self.samples: list[tuple] = []              # (시각, 5시간 %) → 한도 예측용
        if demo:                                     # 데모: 최근 50분간 서서히 오른 것처럼 미리 채움
            _n = time.time()
            self.samples = [(_n - 3000 + i * 300, 27.0 + i * 1.0) for i in range(10)]
        self.setFixedSize(CW + M * 2, self.ch() + M * 2)
        self.setWindowOpacity(self.settings.get("opacity", 1.0))
        self.setMouseTracking(True)

        # 상태
        self.usage: dict | None = None
        self.stats: dict | None = None
        self.five = self.week = 0.0           # 애니메이션 표시값
        self.tok_disp = 0.0
        self.flash = 0.0                      # 숫자가 올라가는 중일 때 반짝임(0~1)
        self.range_key = self.settings.get("range", "today")
        self.include_cache = self.settings.get("include_cache", True)
        self.last_usage_ok = 0.0
        self.email = None
        self.logo = QPixmap()
        self.logo.loadFromData(base64.b64decode(LOGO_B64))
        self.setup_tray()
        self.consented = bool(self.settings.get("consented", False))
        self.checks = {"installed": check_installed(), "logged": check_logged_in()}
        self._press = None
        self._drag = None
        self._hit = {}
        self.t0 = time.time()

        # 위치
        pos = self.settings.get("pos")
        if pos:
            self.move(*pos)
        else:
            g = QApplication.primaryScreen().availableGeometry()
            self.move(g.right() - self.width() - 20, g.top() + 20)

        # 워커
        self.bus = Bus()
        self.bus.usage.connect(self.on_usage)
        self.bus.tokens.connect(self.on_tokens)
        self.bus.update.connect(self.on_update)
        self.bus.error.connect(self.on_error)
        self._err_sent: dict = {}
        self._err_shown: set = set()
        self.demo = DemoData()
        self.scanner = TokenScanner()
        self.refresh_evt = threading.Event()
        threading.Thread(target=self._token_loop, daemon=True).start()
        threading.Thread(target=self._usage_loop, daemon=True).start()
        self.dl_count = self.settings.get("dl_count") if GITHUB_REPO else None
        if self.demo_mode:
            self.dl_count = 1234
        threading.Thread(target=self._dl_loop, daemon=True).start()
        threading.Thread(target=self._stats_loop, daemon=True).start()
        threading.Thread(target=self._update_loop, daemon=True).start()
        if not self.settings.get("install_id"):               # 무작위 설치 번호 (통계를 켠 경우에만 전송됨)
            self.settings["install_id"] = uuid.uuid4().hex
            save_settings(self.settings)
        prev_ver = self.settings.get("last_seen_version")       # 업데이트가 실제로 적용됐는지 바로 알려줌 (버전이 바뀐 채 처음 켜졌을 때 1회)
        if prev_ver and prev_ver != APP_VERSION and not self.demo_mode:
            QTimer.singleShot(1000, lambda: self._notify_updated(prev_ver))
        if self.settings.get("last_seen_version") != APP_VERSION:
            self.settings["last_seen_version"] = APP_VERSION
            save_settings(self.settings)
        QTimer.singleShot(3000, self.ask_privacy_choices)
        QTimer.singleShot(5000, self.ask_direct_fallback)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)
        self.chk_timer = QTimer(self)                 # 연동 전에는 2초마다 설치/로그인 여부 확인
        self.chk_timer.timeout.connect(self.refresh_checks)
        self.chk_timer.start(2000)

    # ── 동의 / 연동 ──
    def active(self) -> bool:
        return self.consented or self.demo_mode

    def refresh_checks(self):
        if not self.consented:
            self.checks = {"installed": check_installed(), "logged": check_logged_in()}

    def give_consent(self):
        if not (self.checks["installed"] and self.checks["logged"]):
            return
        self.consented = True
        self.settings["consented"] = True
        self.settings["direct_query"] = True                    # 연동 안내에서 동의받음: 실행 중인 Claude Code 와 무관하게 한도를 바로 조회
        save_settings(self.settings)
        ok, msg = aihook.install()                               # 상태줄 + 응답 시작/끝 훅 연동 (원래 설정은 백업)
        if not ok:
            box = QMessageBox(QMessageBox.Icon.Warning, APP_TITLE,
                               E("E401", msg) + "\n\n토큰 수는 표시되지만 한도(%)는 나오지 않을 수 있어요.",
                               QMessageBox.StandardButton.Ok, self)
            _front(box); box.exec()
        self.refresh_evt.set()
        QTimer.singleShot(600, self.ask_privacy_choices)

    def revoke_consent(self):
        aihook.remove()                                          # Claude Code 설정을 원래대로 되돌림
        self.consented = False
        self.settings["consented"] = False
        save_settings(self.settings)
        self.scanner = TokenScanner()
        self.usage = None; self.stats = None; self.last_usage_ok = 0.0
        self.five = self.week = 0.0; self.tok_disp = 0.0

    # ── 익명 통계 · 오류 보고 · 새 버전 ──
    def show_payload(self):
        examples = [{"code": "E104", "detail": "응답 형식이 달라졌어요", "version": APP_VERSION, "os": os_label(), "ts": int(time.time())}]
        if STATS_URL:
            examples.insert(0, stats_payload(self.settings, "hb"))
        box = QMessageBox(QMessageBox.Icon.Information, "보내는 내용",
                           "켜기를 선택한 경우에만, 아래와 같은 내용만 보냅니다.\n"
                           "로그인 정보, 사용량, 프로젝트 이름, 폴더 경로는 보내지 않아요 (오류 내용도 보내기 전에 지워요).\n\n"
                           + json.dumps(examples, ensure_ascii=False, indent=2),
                           QMessageBox.StandardButton.Ok, self)
        _front(box); box.exec()

    def ask_privacy_choices(self):
        if not STATS_URL or not self.consented or self.demo_mode or self.settings.get("asked_privacy"):
            return
        dlg = QDialog(self)
        _front(dlg)
        dlg.setWindowTitle("익명 통계 (선택)")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("서비스 개선을 위해 아래 항목을 선택할 수 있어요.\n선택하지 않아도 위젯 기능은 똑같이 동작해요."))
        c1 = QCheckBox("익명 사용 통계 보내기 (앱 버전 · 운영체제 · 사용 중 여부)")
        c2 = QCheckBox("오류가 나면 자동으로 알려 주기 (오류 번호 · 내용, 경로 등 개인정보 제거)")
        c1.setChecked(bool(self.settings.get("stats"))); c2.setChecked(bool(self.settings.get("report_errors")))
        lay.addWidget(c1); lay.addWidget(c2)
        row = QHBoxLayout()
        b_view = QPushButton("보내는 내용 보기"); b_view.clicked.connect(self.show_payload)
        b_ok = QPushButton("확인"); b_ok.setDefault(True); b_ok.clicked.connect(dlg.accept)
        row.addWidget(b_view); row.addStretch(1); row.addWidget(b_ok)
        lay.addLayout(row)
        dlg.exec()
        self.settings["stats"] = c1.isChecked()
        self.settings["report_errors"] = c2.isChecked()
        self.settings["asked_privacy"] = True
        save_settings(self.settings)

    def toggle_setting(self, key: str, default=False):
        self.settings[key] = not bool(self.settings.get(key, default))
        save_settings(self.settings)

    def ask_direct_fallback(self):
        """이미 켜져 있는 Claude Code 는 새 연동을 읽지 않으므로, 한도 값이 없으면 직접 조회를 한 번 제안"""
        if (self.demo_mode or not self.consented or self.settings.get("direct_query", False)
                or self.settings.get("asked_direct") or read_hook_usage() or not check_logged_in()):
            return
        self.settings["asked_direct"] = True
        save_settings(self.settings)
        box = QMessageBox(QMessageBox.Icon.Question, "한도 바로 가져오기",
                           "실행 중인 Claude Code는 새 연동을 다시 읽지 않아서, 재시작하기 전까지 한도(%)를 받을 수 없어요.\n\n"
                           "지금 바로 보려면 이 PC의 Claude 로그인 정보로 Anthropic 서버(api.anthropic.com)에서 한도를 직접 조회할 수 있어요.\n"
                           "(비공식 방식이라 막히거나 바뀔 수 있어요. 나중에 우클릭 메뉴에서 끌 수 있어요.)\n\n켤까요?",
                           QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        _front(box); r = box.exec()
        if r == QMessageBox.StandardButton.Yes:
            self.settings["direct_query"] = True
            save_settings(self.settings)
            self.refresh_evt.set()

    def toggle_direct_query(self):
        if not self.settings.get("direct_query", False):
            box = QMessageBox(QMessageBox.Icon.Question, "로그인 정보로 직접 조회",
                               "이 PC의 Claude 로그인 정보를 읽어 Anthropic 서버(api.anthropic.com)로 한도를 직접 조회합니다.\n"
                               "비공식 방식이라 막히거나 바뀔 수 있어요.\n"
                               "데스크톱 앱·웹 대화의 한도 변화도 바로 반영되는 장점이 있어요.\n\n켤까요?",
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
            _front(box); r = box.exec()
            if r != QMessageBox.StandardButton.Yes:
                return
            self.settings["direct_query"] = True
        else:
            self.settings["direct_query"] = False
        save_settings(self.settings)
        self.refresh_evt.set()

    def report_error(self, code: str, detail: str = "", force: bool = False):
        if not force and not self.settings.get("report_errors"):
            return
        now = time.time()
        if not force and now - self._err_sent.get(code, 0) < 3600:      # 같은 오류는 1시간에 한 번만
            return
        self._err_sent[code] = now
        threading.Thread(target=post_error_report, args=(code, sanitize(detail)), daemon=True).start()

    def on_error(self, info):
        code, detail = info.get("code", "E900"), info.get("detail", "")
        if code in self._err_shown or len(self._err_shown) >= 3:        # 같은 오류/연속 오류로 창이 쌓이지 않게
            return
        self._err_shown.add(code)
        self.report_error(code, detail)
        box = QMessageBox(self)
        _front(box)
        box.setWindowTitle(APP_TITLE)
        box.setText(f"예기치 않은 오류가 발생했어요 ({code})\n앱은 계속 사용할 수 있어요. 반복되면 문의해 주세요.")
        b_mail = box.addButton("문의하기", QMessageBox.ButtonRole.AcceptRole)
        b_send = box.addButton("오류 내용 보내기", QMessageBox.ButtonRole.ActionRole) if not self.settings.get("report_errors") else None
        box.addButton("닫기", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is b_mail:
            QDesktopServices.openUrl(contact_mailto(code, sanitize(detail)))
        elif b_send is not None and box.clickedButton() is b_send:
            self.report_error(code, detail, force=True)

    def _stats_loop(self):
        time.sleep(15)
        while True:
            try:
                if STATS_URL and self.settings.get("stats") and not self.demo_mode:
                    post_json(stats_payload(self.settings, "hb"))
            except Exception:
                pass
            time.sleep(300)

    def _update_loop(self):
        time.sleep(3)                                     # 창이 뜨고 잠깐 뒤 바로 확인 (예전엔 20초 대기)
        first = True
        while True:
            try:
                if GITHUB_REPO and not self.demo_mode and self.settings.get("auto_update_check", True):
                    info = fetch_update_info(); info["manual"] = first        # 실행 직후 1회는 결과를 팝업으로 바로 보여줌
                    self.bus.update.emit(info)
            except Exception:
                pass
            first = False
            time.sleep(UPDATE_CHECK_SEC)

    def _notify_updated(self, prev_ver: str):
        """자동 업데이트 뒤 다시 켜졌을 때, 실제로 새 버전이 적용됐다는 걸 눈으로 바로 확인시켜 줌"""
        box = QMessageBox(QMessageBox.Icon.Information, APP_TITLE,
                           f"업데이트가 적용됐어요! (v{prev_ver} → v{APP_VERSION})",
                           QMessageBox.StandardButton.Ok, self)
        _front(box); box.exec()

    def check_update(self, manual: bool = True):
        def work():
            info = fetch_update_info(); info["manual"] = manual
            self.bus.update.emit(info)
        threading.Thread(target=work, daemon=True).start()

    def on_update(self, info):
        manual = bool(info.get("manual"))
        cur, mn, lat = parse_ver(APP_VERSION), parse_ver(info.get("min") or ""), parse_ver(info.get("latest") or "")
        url = info.get("url") or f"https://github.com/{GITHUB_REPO}/releases/latest"
        if mn and cur and cur < mn:                                      # 긴급 차단: 최소 버전 파일이 있을 때만
            box = QMessageBox(self)
            _front(box)
            box.setWindowTitle(APP_TITLE)
            box.setText(f"필수 업데이트가 있어요\n이 버전(v{APP_VERSION})은 더 이상 사용할 수 없어요. 새 버전(v{info.get('latest') or info.get('min')})으로 업데이트해 주세요.")
            b = box.addButton("업데이트", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("종료", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is b:
                QDesktopServices.openUrl(QUrl(url))
            QApplication.quit()
            return
        if lat and cur and lat > cur:
            tag = info["latest"]
            if not manual and (self.settings.get("update_skip") == tag or time.time() < self.settings.get("update_snooze", 0)):
                return
            box = QMessageBox(self)
            _front(box)
            box.setWindowTitle(APP_TITLE)
            notes = (info.get("notes") or "").strip().splitlines()
            box.setText(f"새 버전 v{tag}이 나왔어요 (현재 v{APP_VERSION})" + (("\n\n" + "\n".join(notes[:4])) if notes else ""))
            b_up = box.addButton("업데이트", QMessageBox.ButtonRole.AcceptRole)
            b_later = box.addButton("나중에", QMessageBox.ButtonRole.RejectRole)
            b_skip = box.addButton("이 버전 건너뛰기", QMessageBox.ButtonRole.DestructiveRole)
            box.exec()
            c = box.clickedButton()
            if c is b_up:
                self.start_self_update(url)
            elif c is b_skip:
                self.settings["update_skip"] = tag; save_settings(self.settings)
            else:
                self.settings["update_snooze"] = time.time() + 20 * 3600; save_settings(self.settings)
        elif manual:
            if info.get("ok"):
                box = QMessageBox(QMessageBox.Icon.Information, APP_TITLE, f"최신 버전이에요 (v{APP_VERSION})",
                                   QMessageBox.StandardButton.Ok, self)
            else:
                box = QMessageBox(QMessageBox.Icon.Warning, APP_TITLE, E("E108"), QMessageBox.StandardButton.Ok, self)
            _front(box); box.exec()

    def start_self_update(self, fallback_url: str):
        """앱 안에서 설치 파일을 받아(해시 확인) 조용히 설치 후 다시 실행. 안 되면 릴리스 페이지를 엽니다."""
        if not (sys.platform == "win32" and getattr(sys, "frozen", False) and GITHUB_REPO):
            QDesktopServices.openUrl(QUrl(fallback_url)); return
        box = QMessageBox(self); box.setWindowTitle(APP_TITLE); box.setText("새 버전을 내려받는 중이에요…\n잠시만 기다려 주세요.")
        box.setStandardButtons(QMessageBox.StandardButton.NoButton); _front(box); box.show()
        st = {"done": False, "path": None, "err": ""}

        def work():
            import hashlib, tempfile
            base = f"https://github.com/{GITHUB_REPO}/releases/latest/download/"
            name = "AI-Token-Monitoring-Setup.exe"
            try:
                def get(u):
                    rq = urllib.request.Request(u, headers={"User-Agent": "ai-token-monitoring-updater"})
                    with urllib.request.urlopen(rq, timeout=60) as r:
                        return r.read()
                sums = get(base + "SHA256SUMS.txt").decode("utf-8", "ignore")
                want = next((ln.split()[0].lower() for ln in sums.splitlines() if name in ln), "")
                data = get(base + name)
                if not want or hashlib.sha256(data).hexdigest() != want:
                    raise ValueError("해시 불일치")
                d = Path(tempfile.mkdtemp(prefix="aitm-update-"))
                p = d / name
                p.write_bytes(data)
                st["path"] = p
            except Exception as ex:
                st["err"] = str(ex)
            st["done"] = True
        threading.Thread(target=work, daemon=True).start()

        def poll():
            if not st["done"]:
                return
            tm.stop(); box.close()
            if st["path"]:
                try:
                    subprocess.Popen([str(st["path"]), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                                     creationflags=0x00000008 | 0x00000200, close_fds=True)   # DETACHED | NEW_GROUP
                    QApplication.quit(); return
                except Exception as ex:
                    st["err"] = str(ex)
            fail_box = QMessageBox(QMessageBox.Icon.Warning, APP_TITLE,
                                    "자동 업데이트에 실패했어요. 다운로드 페이지를 열게요.\n(" + st["err"] + ")",
                                    QMessageBox.StandardButton.Ok, self)
            _front(fail_box); fail_box.exec()
            QDesktopServices.openUrl(QUrl(fallback_url))
        tm = QTimer(self); tm.timeout.connect(poll); tm.start(300)

    # ── 워커 ──
    def _token_loop(self):
        while True:
            try:
                if self.active():
                    self.bus.tokens.emit(self.demo.tokens() if self.demo_mode else self.scanner.scan())
            except Exception:
                pass
            time.sleep(TOKEN_POLL_SEC)

    def _dl_loop(self):
        """GitHub 릴리스 자산의 download_count 합계를 하루 몇 번만 조회 (실패하면 마지막 값 유지)"""
        if not GITHUB_REPO or self.demo_mode:
            return
        while True:
            last = float(self.settings.get("dl_ts", 0) or 0)
            wait = DL_REFRESH_SEC - (time.time() - last)
            if wait > 0:
                time.sleep(min(wait, 3600)); continue
            try:
                rq = urllib.request.Request(f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=100",
                                            headers={"Accept": "application/vnd.github+json", "User-Agent": "ClaudeTokenMonitoring"})
                with urllib.request.urlopen(rq, timeout=10) as r:
                    rel = json.loads(r.read().decode("utf-8"))
                n = sum(int(a.get("download_count", 0)) for x in rel for a in x.get("assets", []))
                self.dl_count = n
                self.settings["dl_count"] = n; self.settings["dl_ts"] = time.time()
                save_settings(self.settings)
            except Exception:
                self.settings["dl_ts"] = time.time() - DL_REFRESH_SEC + 1800      # 실패 시 30분 뒤 재시도
            time.sleep(60)

    def _usage_loop(self):
        fails = 0
        first = True
        while True:
            wait = USAGE_POLL_SEC
            if not self.active():
                self.refresh_evt.wait(1); self.refresh_evt.clear()
                continue
            try:
                if first and not self.demo_mode:
                    first = False
                    cached = load_usage_cache()
                    if cached:                                   # 재시작 직후: 저장된 값을 먼저 보여주고
                        self.bus.usage.emit(cached[0])
                        age = time.time() - cached[1]
                        if age < USAGE_POLL_SEC:                 # 방금 조회했다면 API를 또 부르지 않음
                            self.refresh_evt.wait(USAGE_POLL_SEC - age); self.refresh_evt.clear()
                            continue
                r = self.demo.usage() if self.demo_mode else fetch_usage_combined(bool(self.settings.get("direct_query", False)))
                if r.get("backoff"):
                    fails += 1
                    wait = min(max(r["backoff"], 300 * fails), 1800)   # 연속 제한이면 점점 길게 (최대 30분)
                    r["error"] = E("E102", f"{max(1, round(wait / 60))}분 뒤 자동 재시도")
                else:
                    fails = 0
                    if r.get("ok") and not r.get("src") and not self.demo_mode:
                        save_usage_cache(r)
                self.bus.usage.emit(r)
            except Exception:
                pass
            self.refresh_evt.wait(wait)
            self.refresh_evt.clear()

    def on_usage(self, r):
        try:
            accts = discover_accounts()
            d = ACTIVE_DIR or (accts[0]["dir"] if accts else None)
            self.email = read_email(d) if d else None
        except Exception:
            self.email = None
        if r.get("ok"):
            try:        # 한도 %가 올랐다면(데스크톱 앱·웹 대화 포함) 로그가 없어도 '일하는 중'으로 전환
                if r.get("src") != "cache" and not self.demo_mode:
                    for k in ("five", "week"):
                        cur = (r.get(k) or [None])[0]
                        prev = ((self.usage or {}).get(k) or [None])[0]
                        if cur is not None and prev is not None and cur > prev + 1e-6:
                            self.work_until_u = max(self.work_until_u, time.time() + 45)
            except Exception:
                pass
            self.usage = r
            self.last_usage_ok = time.time()
            if r.get("five") and r.get("src") != "cache":
                self.add_sample(r["five"][0])
        else:
            # 이전 값이 있으면 유지하고 오류만 표시
            self.usage = {**(self.usage or {}), "ok": False, "error": r["error"]}
            if r.get("code") in ("E103", "E104", "E105", "E107"):
                self.report_error(r["code"], r.get("error", ""))

    def add_sample(self, pct: float):
        now = time.time()
        if self.samples and pct < self.samples[-1][1] - 5:          # 한도가 초기화됨 → 새 구간
            self.samples = []
        if not self.samples or now - self.samples[-1][0] >= 20:
            self.samples.append((now, pct))
        self.samples = [x for x in self.samples if x[0] >= now - 2 * 3600]

    def forecast(self):
        """최근 1시간의 5시간 한도 증가 속도로 '언제 한도에 닿는지' 예측"""
        five = (self.usage or {}).get("five")
        if not five:
            return {"state": "none"}
        now = time.time()
        pct, reset = five[0], five[1]
        win = [x for x in self.samples if x[0] >= now - 3600]
        if len(win) < 2 or win[-1][0] - win[0][0] < 240:
            return {"state": "collecting", "pct": pct, "reset": reset}
        slope = (win[-1][1] - win[0][1]) / ((win[-1][0] - win[0][0]) / 3600.0)      # %/시간
        left = (reset - now) / 3600.0 if reset else None
        if slope < 0.3:
            return {"state": "idle", "pct": pct, "reset": reset, "slope": max(slope, 0.0), "proj": pct}
        eta_h = (100.0 - pct) / slope
        hit = left is None or eta_h < left
        proj = 100.0 if hit else min(100.0, pct + slope * left)
        return {"state": "hit" if hit else "safe", "pct": pct, "reset": reset, "slope": slope, "eta_h": eta_h, "proj": proj}

    def on_tokens(self, s):
        self.stats = s
        try:                                           # 조금이라도 토큰이 늘면 바로 '일하는 중'으로 전환
            tot = sum(s.get("today") or [])
            if self._prev_total is not None and tot > self._prev_total:
                self.work_until = time.time() + 12
            self._prev_total = tot
        except Exception:
            pass

    def hook_state(self, now):
        """Claude Code 훅이 기록한 세션별 상태 → (working, 마지막 이벤트 시각) 또는 None. 0.3초 캐시"""
        t, v = self._hk
        if now - t < 0.3:
            return v
        working, last = False, 0.0
        found = False
        try:
            for d in claude_config_dirs():
                f = d / "usage_widget_state.json"
                if not f.exists():
                    continue
                for st, ts in (json.loads(f.read_text("utf-8")).get("sessions") or {}).values():
                    ts = float(ts)
                    found = True
                    last = max(last, ts)
                    if st == "work" and now - ts < 900:          # 15분 넘게 신호가 없으면 비정상 종료로 보고 무시
                        working = True
        except Exception:
            found = False
        v = (working, last) if found else None
        self._hk = (now, v)
        return v

    def is_working(self, now=None) -> bool:
        now = now or time.time()
        h = self.hook_state(now)
        if h and h[0]:
            return True                                   # 훅: 응답 중
        if h and now - h[1] < 180:
            return False                                  # 훅: 방금 끝남 → 로그·한도 지연분 때문에 다시 움직이지 않게
        log = now < self.work_until or bool(self.stats and now - self.stats["last_ts"] < 12)
        return bool(log or now < self.work_until_u)

    def activity_level(self, now) -> int:
        """0=쉬는 중(쿨쿨) · 1=조금 씀(어슬렁) · 2=많이 씀/응답 중(열심히 코딩)"""
        if not self.is_working(now):
            return 0
        h = self.hook_state(now)
        if (h and h[0]) or now < self.work_until_u:
            return 2
        return 2 if float((self.stats or {}).get("rate", 0) or 0) >= MASCOT_BUSY_RATE else 1

    def draw_mascot_rb(self, p, fx0, gy, now):
        last, self._rb_last = self._rb_last, now
        dt = min(0.1, max(0.0, now - last)) if last else 0.0
        rate = float((self.stats or {}).get("rate", 0) or 0)
        lv = self.activity_level(now)
        rate_eff = max(rate, 1500.0) if lv == 2 else rate            # 응답 중이면 속도 신호가 약해도 부지런히
        self._rb.update(dt, lv, rate_eff)
        draw_robot_mascot(p, fx0, gy, self._rb.pose(), rate_eff, now, MASCOT_SCALE)

    # ── 애니메이션 ──
    def tick(self):
        def ease(cur, tgt, k=0.12):
            d = tgt - cur
            return tgt if abs(d) < 0.05 else cur + d * k
        if self.flip:
            multi = getattr(self, "flip_goal", None) is not None and ((self.flip_goal - self.page) % len(PAGES) not in (0, 1, len(PAGES) - 1))
            self.flip["t"] += 0.13 if multi else 0.075                    # 여러 장 건너뛸 때는 더 빠르게
            if self.flip["t"] >= 1.0:
                d = self.flip["dir"]
                self.page = (self.page + d) % len(PAGES)
                self.flip = None
                if getattr(self, "flip_goal", None) is not None and self.page != self.flip_goal:
                    self.start_flip(d, goal=self.flip_goal)            # 목표 카드까지 이어서 넘김
        if self.height() != self.ch() + M * 2:          # 연동/해제 등으로 접힘 상태가 바뀐 경우 크기 맞춤
            self.apply_size()
        self.update_tray()
        u = self.usage or {}
        self.five = ease(self.five, (u.get("five") or (0, 0))[0])
        self.week = ease(self.week, (u.get("week") or (0, 0))[0])
        tgt = self._tok_target()
        d = tgt - self.tok_disp
        if abs(d) < 1:
            self.tok_disp = tgt
            self.flash *= 0.90
        else:
            # 새 값까지 빠르게 세어 올라간다 (멀수록 크게, 가까워도 최소 몇 개씩)
            step = max(abs(d) * 0.16, min(abs(d), 12.0))
            self.tok_disp += math.copysign(step, d)
            self.flash = 1.0
        self.update()

    def _sel(self):
        if not self.stats:
            return [0, 0, 0, 0]
        return self.stats["h5" if self.range_key == "h5" else "today"]

    def _tok_target(self):
        i, o, cw, cr = self._sel()
        return i + o + cw + (cr if self.include_cache else 0)

    # ── 트레이 ──
    def make_logo_icon(self) -> QIcon:
        pm = QPixmap(64, 64); pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm); q.setRenderHint(QPainter.RenderHint.Antialiasing); q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        q.setPen(Qt.PenStyle.NoPen); q.setBrush(QColor(12, 12, 14)); q.drawRoundedRect(QRectF(0, 0, 64, 64), 14, 14)
        w = 54.0; h = w * self.logo.height() / max(1, self.logo.width())
        q.drawPixmap(QRectF((64 - w) / 2, (64 - h) / 2, w, h), self.logo, QRectF(self.logo.rect()))
        q.end()
        return QIcon(pm)

    def make_pct_icon(self, pct) -> QIcon:
        """트레이용 아이콘: 5시간 한도 %를 굵은 숫자로. 평소 주황, 80% 이상 빨강, 95% 이상 진한 빨강."""
        S = 128
        pm = QPixmap(S, S); pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm); q.setRenderHint(QPainter.RenderHint.Antialiasing); q.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        col = "#FF6B5E" if pct >= 95 else "#FF5252" if pct >= 80 else "#FF9D5C"
        q.setPen(Qt.PenStyle.NoPen); q.setBrush(QColor(14, 14, 17, 245)); q.drawRoundedRect(QRectF(2, 2, S - 4, S - 4), 26, 26)
        q.setPen(QPen(C(col, 200), 5)); q.setBrush(Qt.BrushStyle.NoBrush); q.drawRoundedRect(QRectF(4, 4, S - 8, S - 8), 24, 24)
        txt = str(int(round(min(pct, 100))))
        px = 92 if len(txt) <= 2 else 66                          # 3자리(100)는 글자를 줄여서 맞춤
        f = QFont(); f.setBold(True); f.setPixelSize(px); q.setFont(f); q.setPen(C(col))
        q.drawText(QRectF(0, 0, S, S + 4), int(Qt.AlignmentFlag.AlignCenter), txt)
        q.end()
        return QIcon(pm)

    def update_tray(self):
        """5시간 한도 값이 바뀌었을 때만 아이콘/툴팁을 다시 만든다."""
        u = self.usage or {}
        five, week = u.get("five"), u.get("week")
        if self.active() and five:
            key = (int(round(five[0])), int(round(week[0])) if week else None, fmt_reset(five[1]))
        else:
            key = None
        if key == getattr(self, "_tray_key", "init"):
            return
        self._tray_key = key
        if key is None:
            self.tray.setIcon(self.tray_icon); self.tray.setToolTip(APP_TITLE)
        else:
            self.tray.setIcon(self.make_pct_icon(five[0]))
            tip = f"{APP_TITLE}\n5시간 한도 {key[0]}%"
            if key[1] is not None:
                tip += f"  ·  주간 {key[1]}%"
            self.tray.setToolTip(tip + f"\n{key[2]}")

    def setup_tray(self):
        self.tray_icon = self.make_logo_icon()
        self.setWindowIcon(self.tray_icon)
        self.tray = QSystemTrayIcon(self.tray_icon, self)
        self.tray.setToolTip(APP_TITLE)
        self.tray_menu = QMenu()
        self.tray_menu.setStyleSheet("QMenu{background:#1c1b21;color:#eee;border:1px solid #333;padding:6px;border-radius:8px}"
                                     "QMenu::item{padding:6px 22px;border-radius:5px}QMenu::item:selected{background:#3a2a24}")
        t = QAction(f"{APP_TITLE}  v{APP_VERSION}", self.tray_menu); t.setEnabled(False); self.tray_menu.addAction(t); self.tray_menu.addSeparator()
        a = QAction("위젯 열기", self.tray_menu); a.triggered.connect(self.restore_from_tray); self.tray_menu.addAction(a)
        a = QAction("새 버전 확인", self.tray_menu); a.triggered.connect(lambda: self.check_update(True)); self.tray_menu.addAction(a)
        a = QAction("종료", self.tray_menu); a.triggered.connect(QApplication.quit); self.tray_menu.addAction(a)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(lambda r: self.restore_from_tray() if r in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self._tray_hint_shown = False
        self._tray_key = "init"
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()                                    # 아이콘은 항상 표시 (5시간 한도 % 실시간 표시)

    def hide_to_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.showMessage(APP_TITLE, "트레이로 숨겼어요. 아이콘을 누르면 다시 나타납니다.", self.tray_icon, 4000)

    def restore_from_tray(self):
        self.show(); self.raise_(); self.activateWindow()

    # ── 접기/펼치기 ──
    def is_collapsed(self) -> bool:
        return self.collapsed and self.active()        # 연동 전(온보딩)에는 항상 펼침

    def ch(self) -> int:
        return CH_COLLAPSED if self.is_collapsed() else CH

    def toggle_collapsed(self):
        self.collapsed = not self.collapsed
        self.settings["collapsed"] = self.collapsed
        save_settings(self.settings)
        self.apply_size()

    def apply_size(self):
        self.setFixedSize(CW + M * 2, self.ch() + M * 2)
        scr = self.screen()
        if scr:                                         # 펼칠 때 화면 아래로 넘어가면 위로 올림
            ag = scr.availableGeometry()
            y = min(self.y(), ag.bottom() - self.height() + 1)
            self.move(self.x(), max(ag.top(), y))
            self.settings["pos"] = [self.x(), self.y()]
            save_settings(self.settings)
        self.update()

    def draw_toggle(self, p, x0, W, ly):
        """구분선 가운데의 접기/펼치기 버튼"""
        c = QPointF(M + CW / 2, ly)
        p.setPen(QPen(C("#ffffff", 34), 1)); p.setBrush(QColor(30, 29, 36, 255))
        p.drawEllipse(c, 11, 11)
        p.setPen(QPen(C("#FFB594", 230), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        d = 3.2 if self.is_collapsed() else -3.2          # 접힘: ▼ (펼치기)  /  펼침: ▲ (접기)
        p.drawPolyline([QPointF(c.x() - 4.5, c.y() - d / 2 - 0.3), QPointF(c.x(), c.y() + d / 2 - 0.3), QPointF(c.x() + 4.5, c.y() - d / 2 - 0.3)])
        self._hit["toggle"] = QRectF(c.x() - 20, c.y() - 16, 40, 32)

    # ── 입력 ──
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def start_flip(self, d: int, goal=None):
        if self.flip is None and self.active() and not self.is_collapsed():
            n = len(PAGES)
            self.flip_goal = goal if goal is not None else (self.page + d) % n
            self.flip = {"dir": d, "t": 0.0}

    def goto_page(self, i: int):
        n = len(PAGES)
        if self.flip is None and i != self.page:
            d = (i - self.page) % n
            self.start_flip(1 if d <= n // 2 else -1, goal=i)

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if d:
            self.start_flip(1 if d < 0 else -1)

    def _card_rect(self) -> QRectF:
        if not self.active() or self.is_collapsed() or self.flip:
            return QRectF()
        ty = M + 160 + 192
        return QRectF(M + 16, ty, CW - 32, 198 + 14)

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
        else:                                                      # 카드 위에서는 손가락 커서 (눌러서 넘길 수 있음)
            pos = e.position()
            over_btn = any(r.contains(pos) for r in self._hit.values())
            self.setCursor(Qt.CursorShape.PointingHandCursor if (over_btn or self._card_rect().contains(pos)) else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        moved = (e.globalPosition().toPoint() - self._press).manhattanLength()
        self._press = self._drag = None
        if moved < 5:
            p = e.position()
            for k, r in self._hit.items():
                if r.contains(p):
                    if k.startswith("link"):
                        QDesktopServices.openUrl(QUrl(HOME_URL))
                        return
                    if k == "connect":
                        self.give_consent()
                        return
                    if k == "toggle":
                        self.toggle_collapsed()
                        return
                    if k in ("hist7", "hist30"):
                        self.hist_range = 7 if k == "hist7" else 30
                        self.settings["hist_range"] = self.hist_range
                        save_settings(self.settings)
                        self.hist_sel = None
                        return
                    if k.startswith("day_"):
                        self.hist_sel = k[4:]
                        return
                    if k.startswith("hour_"):
                        self.hour_sel = int(k[5:])
                        return
                    self.range_key = k
                    self.settings["range"] = k
                    save_settings(self.settings)
                    return
            # 버튼이 아닌 카드 위를 그냥 클릭하면 다음 카드로 넘김
            if self._card_rect().contains(p):
                self.start_flip(1)
        else:
            self.settings["pos"] = [self.x(), self.y()]
            save_settings(self.settings)

    def contextMenuEvent(self, e):
        m = QMenu(self)
        m.setStyleSheet("QMenu{background:#1c1b21;color:#eee;border:1px solid #333;padding:6px;border-radius:8px}"
                        "QMenu::item{padding:6px 22px;border-radius:5px}"
                        "QMenu::item:selected{background:#3a2a24}")
        a = QAction(f"{APP_TITLE}  v{APP_VERSION}", m); a.setEnabled(False); m.addAction(a)       # 버전 표시
        m.addSeparator()
        accts = discover_accounts()
        if len(accts) > 1:
            sub = m.addMenu("계정 선택")
            cur = ACTIVE_DIR or accts[0]["dir"]
            for ac in accts:
                label = ac["email"] or str(ac["dir"])
                act = QAction(label, sub, checkable=True, checked=(Path(ac["dir"]) == Path(cur)))
                act.triggered.connect(lambda _=False, d=ac["dir"]: self.switch_account(d))
                sub.addAction(act)
        # ── 보기 (중메뉴) ──
        grp = m.addMenu("보기")
        if self.active():
            a = QAction("한도·토큰 펼치기" if self.collapsed else "한도·토큰 접기", grp); a.triggered.connect(self.toggle_collapsed); grp.addAction(a)
        a = QAction("트레이로 숨기기", grp); a.triggered.connect(self.hide_to_tray); grp.addAction(a)
        a = QAction("지금 새로고침", grp); a.triggered.connect(self.refresh_evt.set); grp.addAction(a)

        # ── 창 표시 설정 (중메뉴) ──
        grp = m.addMenu("창 표시 설정")
        a = QAction("항상 위에 표시", grp, checkable=True, checked=self.settings.get("topmost", True))
        a.triggered.connect(self.toggle_topmost); grp.addAction(a)
        a = QAction("토큰에 캐시 포함", grp, checkable=True, checked=self.include_cache)
        a.triggered.connect(self.toggle_cache); grp.addAction(a)
        sub = grp.addMenu("투명도")
        for v in (100, 90, 80, 70, 60):
            act = QAction(f"{v}%", sub); act.triggered.connect(lambda _=False, v=v: self.set_opacity(v / 100)); sub.addAction(act)

        # ── Claude 연동 (중메뉴) ──
        if self.consented and not self.demo_mode:
            grp = m.addMenu("Claude 연동")
            a = QAction("로그인 정보로 직접 조회 (고급)", grp, checkable=True, checked=bool(self.settings.get("direct_query", False)))
            a.triggered.connect(self.toggle_direct_query); grp.addAction(a)
            a = QAction("Claude 연동 해제", grp); a.triggered.connect(self.revoke_consent); grp.addAction(a)
        # ── 익명 통계 · 오류 보고 (중메뉴, 오류 보고는 STATS_URL 없이도 항상 가능) ──
        sub = m.addMenu("익명 통계 · 오류 보고")
        if STATS_URL:
            a = QAction("익명 사용 통계 보내기", sub, checkable=True, checked=bool(self.settings.get("stats")))
            a.triggered.connect(lambda: self.toggle_setting("stats")); sub.addAction(a)
        a = QAction("오류가 나면 자동으로 알려 주기", sub, checkable=True, checked=bool(self.settings.get("report_errors")))
        a.triggered.connect(lambda: self.toggle_setting("report_errors")); sub.addAction(a)
        a = QAction("보내는 내용 보기", sub); a.triggered.connect(self.show_payload); sub.addAction(a)

        # ── 업데이트 · 기타 (중메뉴) ──
        grp = m.addMenu("업데이트 · 기타")
        a = QAction("새 버전 자동 확인", grp, checkable=True, checked=bool(self.settings.get("auto_update_check", True)))
        a.triggered.connect(lambda: self.toggle_setting("auto_update_check", True)); grp.addAction(a)
        a = QAction("새 버전 확인", grp); a.triggered.connect(lambda: self.check_update(True)); grp.addAction(a)
        a = QAction("데모 데이터로 보기", grp, checkable=True, checked=self.demo_mode)
        a.triggered.connect(self.toggle_demo); grp.addAction(a)

        m.addSeparator()
        a = QAction("종료", m); a.triggered.connect(QApplication.quit); m.addAction(a)
        m.exec(e.globalPos())

    def switch_account(self, d):
        global ACTIVE_DIR
        ACTIVE_DIR = Path(d)
        self.settings["config_dir"] = str(d); save_settings(self.settings)
        self.scanner = TokenScanner()
        self.usage = None; self.stats = None; self.last_usage_ok = 0.0
        self.five = self.week = 0.0; self.tok_disp = 0.0
        self.refresh_evt.set()

    def toggle_topmost(self, on):
        self.settings["topmost"] = on; save_settings(self.settings)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on); self.show()

    def toggle_cache(self, on):
        self.include_cache = on; self.settings["include_cache"] = on; save_settings(self.settings)

    def toggle_demo(self, on):
        self.demo_mode = on; self.refresh_evt.set()

    def set_opacity(self, v):
        self.settings["opacity"] = v; save_settings(self.settings); self.setWindowOpacity(v)

    # ── 그리기 도우미 ──
    def txt(self, p, x, y, w, h, s, px, weight=QFont.Weight.Normal, col=None,
            align=Qt.AlignmentFlag.AlignLeft, spacing=0, wrap=False):
        p.setFont(mkfont(px, weight, spacing))
        p.setPen(col or C("#ffffff", 235))
        if wrap:
            p.drawText(QRectF(x, y, w, h), int(align | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), s)
        else:
            p.drawText(QRectF(x, y, w, h), int(align | Qt.AlignmentFlag.AlignVCenter), s)

    def ring(self, p, cx, cy, r, pct, has):
        t = 11
        rect = QRectF(cx - r, cy - r, r * 2, r * 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(C("#ffffff", 22), t, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(rect)
        frac = max(0.0, min(1.0, pct / 100))
        if has and frac > 0.004:
            if pct >= 90:
                c1, c2 = "#FF9A9A", "#F0443F"
            elif pct >= 70:
                c1, c2 = "#FFD98A", "#F2A33A"
            else:
                c1, c2 = "#FFB594", "#E0643F"
            span = int(-frac * 360 * 16)
            breath = 0.5 + 0.5 * math.sin((time.time() - self.t0) * 1.6)      # 은은하게 숨 쉬는 빛
            k = 0.55 + 0.45 * breath
            # 1) 바깥으로 번지는 빛 (겹겹이 쌓아 부드럽게 퍼지게)
            for extra, a in ((30, 7), (24, 11), (18, 17), (13, 26), (9, 38), (5, 56)):
                p.setPen(QPen(C(c2, int(a * k)), t + extra, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawArc(rect, 90 * 16, span)
            # 2) 본체 (그라데이션)
            g = QConicalGradient(QPointF(cx, cy), 90)
            g.setColorAt(1.0, QColor(c1)); g.setColorAt(max(0.0, 1 - frac), QColor(c2))
            p.setPen(QPen(g, t, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, span)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(c1)); p.drawEllipse(QPointF(cx, cy - r), t / 2, t / 2)   # 시작점 이음새 정리
            p.setBrush(Qt.BrushStyle.NoBrush)
            # 3) 안쪽 하이라이트 (유리관처럼 위쪽이 밝게)
            hr = QRectF(cx - r - 2.2, cy - r - 2.2, (r + 2.2) * 2, (r + 2.2) * 2)
            p.setPen(QPen(C("#FFFFFF", 70), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(hr, 90 * 16, span)
            p.setPen(QPen(C("#FFFFFF", 38), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(cx - r + 3.6, cy - r + 3.6, (r - 3.6) * 2, (r - 3.6) * 2), 90 * 16, span)
            # 4) 끝점에 맺히는 빛
            th = frac * 2 * math.pi
            ex, ey = cx + r * math.sin(th), cy - r * math.cos(th)
            bloom = QRadialGradient(QPointF(ex, ey), 24)
            bloom.setColorAt(0, C(c1, int(150 * k))); bloom.setColorAt(0.4, C(c2, int(60 * k))); bloom.setColorAt(1, C(c2, 0))
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(bloom); p.drawEllipse(QPointF(ex, ey), 24, 24)
            p.setBrush(C("#FFF3EA", 235)); p.drawEllipse(QPointF(ex, ey), 3.2, 3.2)
            p.setBrush(Qt.BrushStyle.NoBrush)
        # 중앙 숫자
        if has:
            s = f"{int(round(pct))}"
            f1, f2 = mkfont(34, QFont.Weight.DemiBold), mkfont(15, QFont.Weight.Medium)
            w1 = QFontMetricsF(f1).horizontalAdvance(s); w2 = QFontMetricsF(f2).horizontalAdvance("%")
            x0 = cx - (w1 + w2 + 2) / 2
            p.setFont(f1); p.setPen(C("#ffffff", 245)); p.drawText(QPointF(x0, cy + 12), s)
            p.setFont(f2); p.setPen(C("#ffffff", 130)); p.drawText(QPointF(x0 + w1 + 2, cy + 12), "%")
        else:
            self.txt(p, cx - r, cy - 20, r * 2, 40, "--", 30, QFont.Weight.DemiBold,
                     C("#ffffff", 90), Qt.AlignmentFlag.AlignHCenter)

    def spark(self, p, rect: QRectF, vals):
        mx = max(max(vals), 1)
        n = len(vals)
        pts = [QPointF(rect.left() + rect.width() * i / (n - 1),
                       rect.bottom() - (rect.height() - 4) * (v / mx) - 1) for i, v in enumerate(vals)]
        # 부드러운 곡선
        path = QPainterPath(pts[0])
        for a, b in zip(pts, pts[1:]):
            mid = (a.x() + b.x()) / 2
            path.cubicTo(QPointF(mid, a.y()), QPointF(mid, b.y()), b)
        area = QPainterPath(path)
        area.lineTo(rect.right(), rect.bottom()); area.lineTo(rect.left(), rect.bottom()); area.closeSubpath()
        g = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        g.setColorAt(0, C(CORAL, 95)); g.setColorAt(1, C(CORAL, 0))
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(g); p.drawPath(area)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(C("#FF9D78"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        e = pts[-1]
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(C(CORAL, 60)); p.drawEllipse(e, 6, 6)
        p.setBrush(C("#FFD2BE")); p.drawEllipse(e, 2.8, 2.8)

    def draw_banner(self, p, x0, W, y):
        """맨 아래 띠 광고: 카드 폭 전체를 가로지르는 검은 띠. [로고] 홈페이지"""
        H = 62
        card = QRectF(M, M, CW, self.ch())
        strip = QRectF(M, M + self.ch() - H, CW, H)
        clip = QPainterPath(); clip.addRoundedRect(card, 26, 26)          # 카드의 둥근 모서리를 그대로 따라감
        p.save(); p.setClipPath(clip)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 255)); p.drawRect(strip)                 # 검은색 띠
        # 일정 간격으로 빛이 한 번 쓸고 지나가는 효과 (광고 느낌)
        cyc = (time.time() - self.t0) % 7.0
        if cyc < 1.4:
            sx = strip.left() - 80 + (CW + 160) * (cyc / 1.4)
            sh = QLinearGradient(sx - 60, 0, sx + 60, 0)
            sh.setColorAt(0, QColor(255, 255, 255, 0)); sh.setColorAt(0.5, QColor(255, 220, 200, 60)); sh.setColorAt(1, QColor(255, 255, 255, 0))
            p.setBrush(sh); p.drawRect(strip)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(C(CORAL, 120), 1)); p.drawLine(QPointF(strip.left(), strip.top() + 0.5), QPointF(strip.right(), strip.top() + 0.5))
        # 로고 (배경 투명 → 검은 띠 위에 바로 올림)
        th_ = 36.0; tw_ = th_ * self.logo.width() / max(1, self.logo.height())
        tile = QRectF(strip.left() + 18, strip.top() + (H - th_) / 2, tw_, th_)
        p.drawPixmap(tile, self.logo, QRectF(self.logo.rect()))
        # 이름 / 문의
        tx = tile.right() + 14
        n = getattr(self, "dl_count", None)
        if n is None:
            self.txt(p, tx, strip.top() + (H - 24) / 2, 190, 24, "uxbiztech.com", 14, QFont.Weight.DemiBold, C("#FF9D78", 240), spacing=0.4)
        else:
            self.txt(p, tx, strip.top() + 9, 190, 24, "uxbiztech.com", 14, QFont.Weight.DemiBold, C("#FF9D78", 240), spacing=0.4)
            cy = strip.top() + 43
            p.setPen(QPen(C("#FFB594", 170), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawLine(QPointF(tx + 4, cy - 4), QPointF(tx + 4, cy + 2.5))                       # ⬇ 다운로드 아이콘
            p.drawPolyline([QPointF(tx + 1, cy - 0.5), QPointF(tx + 4, cy + 2.5), QPointF(tx + 7, cy - 0.5)])
            p.drawLine(QPointF(tx + 1, cy + 5), QPointF(tx + 7, cy + 5))
            self.txt(p, tx + 14, cy - 8, 170, 16, f"{n:,}회 다운로드", 10, QFont.Weight.Medium, C("#FFB594", 180), spacing=0.2)
        # 오른쪽 화살표
        p.setPen(QPen(C("#FFB594", 200), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        ax, ay = strip.right() - 22, strip.center().y()
        p.drawPolyline([QPointF(ax - 3, ay - 5), QPointF(ax + 2, ay), QPointF(ax - 3, ay + 5)])
        p.restore()
        self._hit["link"] = QRectF(strip.left(), strip.top(), tile.right() - strip.left() + 6, H)
        self._hit["link2"] = QRectF(tx, strip.top(), strip.right() - tx, H)

    def paint_onboarding(self, p, x0, W, ly):
        self._hit = {}
        top = ly + 16
        box = QRectF(x0 - 8, top, W + 16, 364)
        p.setBrush(C("#ffffff", 11)); p.setPen(QPen(C("#ffffff", 16), 1)); p.drawRoundedRect(box, 18, 18)
        ix, iw = x0 + 8, W - 16
        self.txt(p, ix, top + 16, iw, 24, "Claude 연동", 17, QFont.Weight.DemiBold, C("#ffffff", 240))
        self.txt(p, ix, top + 42, iw, 18, "한도와 토큰을 보려면 연결이 필요해요", 12, QFont.Weight.Normal, C("#ffffff", 130))

        rows = (("Claude Code 설치", self.checks["installed"],
                 "PowerShell에서  irm https://claude.ai/install.ps1 | iex"),
                ("Claude 로그인", self.checks["logged"],
                 "터미널에서 claude 를 실행해 로그인하세요"))
        for k, (label, ok, hint) in enumerate(rows):
            ry = top + 78 + k * 54
            c = QPointF(ix + 11, ry + 11)
            if ok:
                p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#4ADE80", 40)); p.drawEllipse(c, 13, 13)
                p.setBrush(C("#4ADE80")); p.drawEllipse(c, 10, 10)
                p.setPen(QPen(C("#0b2a16"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPolyline([QPointF(c.x() - 4.2, c.y() + 0.3), QPointF(c.x() - 1.0, c.y() + 3.4), QPointF(c.x() + 4.6, c.y() - 3.2)])
            else:
                p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(QPen(C("#ffffff", 70), 1.6)); p.drawEllipse(c, 10, 10)
            self.txt(p, ix + 32, ry, iw - 90, 22, label, 14, QFont.Weight.DemiBold, C("#ffffff", 235 if ok else 200))
            self.txt(p, ix + iw - 56, ry, 56, 22, "완료" if ok else "필요", 12, QFont.Weight.Medium,
                     C("#4ADE80", 230) if ok else C("#FFB36B", 220), Qt.AlignmentFlag.AlignRight)
            if not ok:
                self.txt(p, ix + 32, ry + 24, iw - 32, 32, hint, 10.5, QFont.Weight.Normal, C("#ffffff", 110), wrap=True)

        # 동의 안내
        nb = QRectF(ix, top + 196, iw, 108)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#000000", 60)); p.drawRoundedRect(nb, 12, 12)
        self.txt(p, nb.x() + 12, nb.y() + 9, nb.width() - 24, nb.height() - 14,
                 "연동하면 Claude Code 작업 기록(토큰 수)을 읽고, 한도(%)를 바로 보여주려고 이 PC의 Claude 로그인 "
                 "정보로 Anthropic 서버(api.anthropic.com)에만 조회합니다. Claude Code 설정에 상태줄 연동도 "
                 "추가해요(되돌릴 수 있음). 그 외 외부로는 보내지 않아요. Anthropic과 무관한 비공식 프로그램입니다.",
                 10, QFont.Weight.Normal, C("#ffffff", 150), wrap=True)

        # 연동하기 버튼
        ready = self.checks["installed"] and self.checks["logged"]
        br = QRectF(ix, top + 312, iw, 44)
        self._hit["connect"] = br
        if ready:
            g = QLinearGradient(br.topLeft(), br.bottomRight())
            g.setColorAt(0, QColor("#F0936B")); g.setColorAt(1, QColor("#D4613C"))
            p.setBrush(C(CORAL, 40)); p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(br.adjusted(-3, -3, 3, 3), 16, 16)
            p.setBrush(g); p.drawRoundedRect(br, 14, 14)
            self.txt(p, br.x(), br.y(), br.width(), br.height(), "연동하기", 15, QFont.Weight.DemiBold, C("#ffffff"), Qt.AlignmentFlag.AlignHCenter)
        else:
            p.setBrush(C("#ffffff", 14)); p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(br, 14, 14)
            self.txt(p, br.x(), br.y(), br.width(), br.height(), "연동하기", 15, QFont.Weight.DemiBold, C("#ffffff", 80), Qt.AlignmentFlag.AlignHCenter)

        # 하단
        self.txt(p, x0, ly + 392, W, 20, "연동하기 전에는 아무 정보도 읽지 않아요", 10.5, QFont.Weight.Normal, C("#ffffff", 90), Qt.AlignmentFlag.AlignHCenter)
        self.draw_banner(p, x0, W, ly + 414)

    # ── 그리기 ──
    def draw_page_tokens(self, p, x0, W, ty, settled, found):
        ix = x0 + 8
        self.txt(p, ix, ty + 10, 150, 22, "CLAUDE CODE · TOKENS", 10.5, QFont.Weight.DemiBold, C("#ffffff", 120), spacing=1.2)
        # 탭 (오늘 / 5시간)
        tabs = (("today", "오늘"), ("h5", "5시간"))
        tx = x0 + W - 8 - 108
        seg = QRectF(tx, ty + 10, 108, 24)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#000000", 70)); p.drawRoundedRect(seg, 12, 12)
        for k, (key, label) in enumerate(tabs):
            r = QRectF(tx + 2 + k * 52, ty + 12, 52, 20)
            if settled:
                self._hit[key] = r.translated(0, 0)
            if (self.range_key if self.range_key in ("today", "h5") else "today") == key:
                p.setBrush(C(CORAL, 235)); p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(r, 10, 10)
                self.txt(p, r.x(), r.y(), r.width(), r.height(), label, 11.5, QFont.Weight.DemiBold, C("#ffffff"), Qt.AlignmentFlag.AlignHCenter)
            else:
                self.txt(p, r.x(), r.y(), r.width(), r.height(), label, 11.5, QFont.Weight.Medium, C("#ffffff", 130), Qt.AlignmentFlag.AlignHCenter)

        big = f"{int(self.tok_disp):,}" if self.stats else "—"
        px = 33.0
        while True:
            fb = mkfont(px, QFont.Weight.DemiBold, -0.5)
            fm = QFontMetricsF(fb)
            dw = max(fm.horizontalAdvance(str(k)) for k in range(10))      # 숫자 칸 폭을 고정해서 흔들림 방지
            tw = sum(dw if c.isdigit() else fm.horizontalAdvance(c) for c in big)
            if tw <= 195 or px <= 20:
                break
            px -= 1                                                          # 숫자가 너무 길면 글자를 조금 줄임
        fl = max(0.0, min(1.0, self.flash))
        p.setFont(fb)
        p.setPen(QColor(int(255), int(255 - 74 * fl), int(255 - 107 * fl), 250))   # 올라가는 동안 살구색
        xx = ix
        for ch in big:
            if ch.isdigit():
                p.drawText(QPointF(xx + (dw - fm.horizontalAdvance(ch)) / 2, ty + 74), ch)
                xx += dw
            else:
                p.drawText(QPointF(xx, ty + 74), ch)
                xx += fm.horizontalAdvance(ch)
        wb = xx - ix
        rate = self.stats["rate"] if self.stats else 0
        if self.stats and rate > 0:
            self.txt(p, x0 + W - 8 - 120, ty + 54, 120, 24, f"▲ {compact(rate)}/분", 12.5, QFont.Weight.DemiBold, C("#FF9D78"), Qt.AlignmentFlag.AlignRight)
        # 스파크라인
        sp = QRectF(ix, ty + 88, W - 16, 36)
        self.spark(p, sp, self.stats["spark"] if self.stats else [0] * 60)
        self.txt(p, ix, ty + 124, 120, 14, "최근 60분", 10, QFont.Weight.Normal, C("#ffffff", 90))
        self.txt(p, ix + W - 16 - 60, ty + 124, 60, 14, "지금", 10, QFont.Weight.Normal, C("#ffffff", 90), Qt.AlignmentFlag.AlignRight)
        # 칩
        i, o, cw, cr = self._sel()
        cols = (("입력", i), ("출력", o), ("캐시", cw + cr))
        cwid = (W - 16) / 3
        for k, (lab, v) in enumerate(cols):
            cx_ = ix + k * cwid
            self.txt(p, cx_, ty + 144, cwid, 16, lab, 10.5, QFont.Weight.Normal, C("#ffffff", 105))
            self.txt(p, cx_, ty + 160, cwid, 20, compact(v) if self.stats else "—", 14, QFont.Weight.DemiBold, C("#ffffff", 225))

    def draw_page_list(self, p, x0, W, ty, field, title):
        """모델별 / 프로젝트별 토큰 (오늘 기준): 이름 · 비율 · 토큰 · 막대"""
        ix = x0 + 8
        self.txt(p, ix, ty + 10, 170, 22, ("MODELS" if field == "by_model" else "PROJECTS") + " · TODAY", 10.5, QFont.Weight.DemiBold, C("#ffffff", 120), spacing=1.2)
        self.txt(p, x0 + W - 8 - 100, ty + 11, 100, 20, "캐시 포함" if self.include_cache else "캐시 제외", 10.5, QFont.Weight.Normal, C("#ffffff", 100), Qt.AlignmentFlag.AlignRight)
        data = (self.stats or {}).get(field) or {}
        rows = []
        for name, v in data.items():
            tot = v[0] + v[1] + v[2] + (v[3] if self.include_cache else 0)
            if tot > 0:
                rows.append((name, tot))
        rows.sort(key=lambda r: -r[1])
        if len(rows) > 5:
            rows = rows[:4] + [("기타", sum(r[1] for r in rows[4:]))]
        if not rows:
            self.txt(p, ix, ty + 90, W - 16, 24, "오늘 기록이 아직 없어요", 12, QFont.Weight.Normal, C("#ffffff", 100), Qt.AlignmentFlag.AlignHCenter)
            return
        total = sum(r[1] for r in rows) or 1
        top = rows[0][1]
        fm = QFontMetricsF(mkfont(12.5, QFont.Weight.Medium))
        inner = W - 16
        for k, (name, v) in enumerate(rows):
            y = ty + 42 + k * 25
            nm = fm.elidedText(name, Qt.TextElideMode.ElideRight, inner - 112)
            self.txt(p, ix, y, inner - 108, 18, nm, 12.5, QFont.Weight.Medium, C("#ffffff", 225))
            self.txt(p, ix + inner - 110, y, 110, 18, f"{v / total * 100:.0f}%  ·  {compact(v)}", 11.5, QFont.Weight.Normal, C("#ffffff", 150), Qt.AlignmentFlag.AlignRight)
            tr = QRectF(ix, y + 20, inner, 4)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#ffffff", 16)); p.drawRoundedRect(tr, 2, 2)
            fw = max(4.0, inner * v / top)
            g = QLinearGradient(tr.left(), 0, tr.left() + fw, 0)
            g.setColorAt(0, C("#E8825D")); g.setColorAt(1, C("#FFB594"))
            p.setBrush(g if k == 0 else C(CORAL, 170 - k * 22)); p.drawRoundedRect(QRectF(tr.left(), tr.top(), fw, 4), 2, 2)

    def draw_page_forecast(self, p, x0, W, ty):
        """한도 예측: 지금 속도로 쓰면 5시간 한도에 언제 닿는지"""
        ix = x0 + 8; inner = W - 16
        self.txt(p, ix, ty + 10, 200, 22, "LIMIT FORECAST · 5H", 10.5, QFont.Weight.DemiBold, C("#ffffff", 120), spacing=1.2)
        f = self.forecast()
        st = f["state"]
        def dur(h):
            m = int(round(h * 60))
            return f"{m // 60}시간 {m % 60}분" if m >= 60 else f"{max(m, 1)}분"
        if st == "none":
            head, sub, col = "—", "한도 값을 불러오는 중이에요", C("#ffffff", 120)
        elif st == "collecting":
            head, sub, col = "측정 중…", "사용 속도를 계산하고 있어요 (몇 분 걸려요)", C("#ffffff", 200)
        elif st == "idle":
            head, sub, col = "여유 있어요", "최근 사용량이 거의 없어요", C("#7BE0A4")
        elif st == "safe":
            head, sub, col = "여유 있어요", "이 속도면 초기화 전에 한도에 닿지 않아요", C("#7BE0A4")
        else:
            head, sub = f"약 {dur(f['eta_h'])} 뒤", "이 속도면 5시간 한도에 도달해요"
            col = C("#FF6B5E") if f["eta_h"] < 1 else C("#FFB36B")
        self.txt(p, ix, ty + 36, inner, 34, head, 25, QFont.Weight.DemiBold, col)
        self.txt(p, ix, ty + 70, inner, 18, sub, 11.5, QFont.Weight.Normal, C("#ffffff", 140))
        # 진행 막대: 지금(%) + 초기화 시점 예상(%)
        pct = f.get("pct", 0.0); proj = f.get("proj", pct)
        bar = QRectF(ix, ty + 98, inner, 12)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#ffffff", 16)); p.drawRoundedRect(bar, 6, 6)
        if st in ("hit", "safe", "idle") and proj > pct:
            pw = max(8.0, inner * proj / 100.0)
            p.setBrush(C("#FF9D78", 70)); p.drawRoundedRect(QRectF(bar.left(), bar.top(), pw, 12), 6, 6)
        if st != "none":
            cw_ = max(10.0, inner * pct / 100.0)
            g = QLinearGradient(bar.left(), 0, bar.left() + cw_, 0)
            g.setColorAt(0, C("#E8825D")); g.setColorAt(1, C("#FFB594"))
            p.setBrush(g); p.drawRoundedRect(QRectF(bar.left(), bar.top(), cw_, 12), 6, 6)
        self.txt(p, ix, ty + 115, inner / 2, 16, f"지금 {pct:.0f}%" if st != "none" else "", 11, QFont.Weight.Medium, C("#ffffff", 190))
        if st in ("hit", "safe", "idle"):
            self.txt(p, ix + inner / 2, ty + 115, inner / 2, 16, f"초기화 시 예상 {proj:.0f}%" if st != "hit" else "한도 100%", 11, QFont.Weight.Normal, C("#ffffff", 130), Qt.AlignmentFlag.AlignRight)
        # 칩
        cwid = inner / 2
        rate = f"{f['slope']:+.0f}%/시간" if "slope" in f and st != "idle" else ("거의 0" if st == "idle" else "—")
        left = fmt_reset(f.get("reset")).replace(" 후 초기화", "") if f.get("reset") else "—"
        for k, (lab, v) in enumerate((("사용 속도", rate), ("초기화까지", left))):
            self.txt(p, ix + k * cwid, ty + 140, cwid, 16, lab, 10.5, QFont.Weight.Normal, C("#ffffff", 105))
            self.txt(p, ix + k * cwid, ty + 155, cwid, 20, v, 14, QFont.Weight.DemiBold, C("#ffffff", 225))

    def draw_face(self, p, box, idx, x0, W, ty, found, settled):
        """카드 한 장 (불투명 바탕 + 내용)"""
        p.setPen(QPen(C("#ffffff", 24), 1)); p.setBrush(QColor(43, 41, 50, 255)); p.drawRoundedRect(box, 18, 18)
        p.save()
        cp = QPainterPath(); cp.addRoundedRect(box, 18, 18); p.setClipPath(cp, Qt.ClipOperation.IntersectClip)
        key = PAGE_KEYS[idx]
        if key == "tokens":
            self.draw_page_tokens(p, x0, W, ty, settled, found)
        elif key == "hourly":
            self.draw_page_hourly(p, x0, W, ty, settled)
        elif key == "forecast":
            self.draw_page_forecast(p, x0, W, ty)
        elif key == "daily":
            self.draw_page_daily(p, x0, W, ty, settled)
        else:
            self.draw_page_list(p, x0, W, ty, "by_model" if key == "model" else "by_proj", PAGES[idx])
        p.restore()

    def draw_card_stack(self, p, x0, W, ty, th, found):
        box = QRectF(x0 - 8, ty, W + 16, th)
        n = len(PAGES)
        # 뒤에 겹쳐 있는 카드 두 장 (아래쪽 가장자리만 살짝 보임)
        for dy, inset, col in ((13, 24, QColor(30, 29, 36)), (6.5, 12, QColor(37, 35, 43))):
            r = QRectF(box.left() + inset, box.top() + dy, box.width() - inset * 2, box.height())
            p.setPen(QPen(C("#ffffff", 16), 1)); p.setBrush(col); p.drawRoundedRect(r, 18, 18)
        fl = self.flip
        if not fl:
            self.draw_face(p, box, self.page, x0, W, ty, found, True)
        else:
            t = fl["t"]; e = 1 - (1 - t) ** 3                              # 빠르게 날아가고 천천히 멈춤
            if fl["dir"] > 0:
                flyer, base, f = self.page, (self.page + 1) % n, e
            else:
                flyer, base, f = (self.page - 1) % n, self.page, 1 - e
            p.save()                                                      # 넘어가는 카드가 위젯 밖으로 나가지 않도록 카드 영역 안으로 자름
            _cp = QPainterPath(); _cp.addRoundedRect(box.adjusted(-1, -1, 1, 1), 19, 19); p.setClipPath(_cp)
            # 뒤 카드: 살짝 작고 아래에 있다가 앞으로 올라옴
            p.save()
            pv = QPointF(box.center().x(), box.bottom())
            p.translate(pv); p.scale(0.95 + 0.05 * f, 0.95 + 0.05 * f); p.translate(-pv.x(), -pv.y() + 7 * (1 - f))
            self.draw_face(p, box, base, x0, W, ty, found, False)
            p.restore()
            # 앞 카드: 왼쪽 위로 기울어지며 날아가 사라짐 (되돌릴 때는 반대로 날아 들어옴)
            if f > 0.002:
                p.save()
                pv = box.bottomLeft()
                p.translate(pv); p.rotate(-9 * f); p.translate(-pv.x(), -pv.y())
                p.translate(-f * box.width() * 0.95, -f * 14)
                p.setOpacity(max(0.0, 1 - f ** 1.5))
                self.draw_face(p, box, flyer, x0, W, ty, found, False)
                p.restore()
            p.restore()

    def draw_page_hourly(self, p, x0, W, ty, settled):
        """오늘 시간대별 토큰: 24개 막대 + 선택한 시간대 상세"""
        ix = x0 + 8; inner = W - 16
        self.txt(p, ix, ty + 10, 170, 22, "HOURLY · TODAY", 10.5, QFont.Weight.DemiBold, C("#ffffff", 120), spacing=1.2)
        self.txt(p, x0 + W - 8 - 100, ty + 11, 100, 20, "캐시 포함" if self.include_cache else "캐시 제외", 10.5, QFont.Weight.Normal, C("#ffffff", 100), Qt.AlignmentFlag.AlignRight)
        hourly = (self.stats or {}).get("hourly") or [[0, 0, 0, 0]] * 24
        now_h = datetime.now().hour

        def tot(v):
            return v[0] + v[1] + v[2] + (v[3] if self.include_cache else 0)
        vals = [tot(v) for v in hourly]
        mx = max(vals) or 1
        sel = self.hour_sel if self.hour_sel is not None else now_h
        v = hourly[sel]
        ap = "오전" if sel < 12 else "오후"
        h12 = sel % 12 or 12
        h2 = (sel + 1) % 24
        lab = f"{ap} {h12}시 ~ {(h2 % 12) or 12}시" + ("  · 지금" if sel == now_h else "")
        self.txt(p, ix, ty + 42, inner * 0.6, 22, lab, 12.5, QFont.Weight.Medium, C("#ffffff", 200))
        self.txt(p, ix + inner * 0.4, ty + 38, inner * 0.6, 28, compact(vals[sel]) if vals[sel] else "0", 21, QFont.Weight.DemiBold, C("#FF9D78"), Qt.AlignmentFlag.AlignRight)
        self.txt(p, ix, ty + 68, inner, 16, f"입력 {compact(v[0])}  ·  출력 {compact(v[1])}  ·  캐시 {compact(v[2] + v[3])}", 10.5, QFont.Weight.Normal, C("#ffffff", 115))
        gap = 2.0
        bw = (inner - gap * 23) / 24
        base_y = ty + 146; max_h = 54.0
        p.setPen(Qt.PenStyle.NoPen)
        for h in range(24):
            x = ix + h * (bw + gap)
            hh = max(2.5, max_h * vals[h] / mx) if vals[h] > 0 else 2.5
            r = QRectF(x, base_y - hh, bw, hh)
            if h == sel:
                g = QLinearGradient(0, r.top(), 0, r.bottom())
                g.setColorAt(0, C("#FFB594")); g.setColorAt(1, C("#E8825D")); p.setBrush(g)
            elif h == now_h:
                p.setBrush(C(CORAL, 205))
            elif h > now_h:
                p.setBrush(C("#ffffff", 12))                      # 아직 오지 않은 시간
            else:
                p.setBrush(C(CORAL, 105) if vals[h] > 0 else C("#ffffff", 22))
            p.drawRoundedRect(r, min(2.5, bw / 2), min(2.5, bw / 2))
            if settled:
                self._hit[f"hour_{h}"] = QRectF(x - gap / 2, ty + 84, bw + gap, 84)
            if h % 6 == 0 or h == 23:
                self.txt(p, x - 8, base_y + 4, bw + 16, 14, str(h), 9.5, QFont.Weight.Medium if h == sel else QFont.Weight.Normal,
                         C("#FFB594", 235) if h == sel else C("#ffffff", 105), Qt.AlignmentFlag.AlignHCenter)

    def draw_page_daily(self, p, x0, W, ty, settled):
        """날짜별 토큰: 막대그래프 (7일/30일) + 선택한 날의 상세"""
        ix = x0 + 8; inner = W - 16
        self.txt(p, ix, ty + 10, 120, 22, "DAILY TOKENS", 10.5, QFont.Weight.DemiBold, C("#ffffff", 120), spacing=1.2)
        # 7일 / 30일
        tx = x0 + W - 8 - 84
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#000000", 70)); p.drawRoundedRect(QRectF(tx, ty + 10, 84, 24), 12, 12)
        for k, (key, lab, val) in enumerate((("hist7", "7일", 7), ("hist30", "30일", 30))):
            r = QRectF(tx + 2 + k * 40, ty + 12, 40, 20)
            if settled:
                self._hit[key] = r
            if self.hist_range == val:
                p.setBrush(C(CORAL, 235)); p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(r, 10, 10)
                self.txt(p, r.x(), r.y(), r.width(), r.height(), lab, 11.5, QFont.Weight.DemiBold, C("#ffffff"), Qt.AlignmentFlag.AlignHCenter)
            else:
                self.txt(p, r.x(), r.y(), r.width(), r.height(), lab, 11.5, QFont.Weight.Medium, C("#ffffff", 130), Qt.AlignmentFlag.AlignHCenter)
        daily = (self.stats or {}).get("daily") or {}
        if (self.stats or {}).get("backfill") == "running":
            self.txt(p, ix + 104, ty + 12, 100, 18, "기록 불러오는 중…", 9.5, QFont.Weight.Normal, C("#FFB594", 150))
        n = self.hist_range
        today = datetime.now().date()
        days = [today - timedelta(days=n - 1 - i) for i in range(n)]
        keys = [d.strftime("%Y-%m-%d") for d in days]

        def tot(v):
            return v[0] + v[1] + v[2] + (v[3] if self.include_cache else 0)
        vals = [tot(daily[k]) if k in daily else 0 for k in keys]
        mx = max(vals) or 1
        sel = self.hist_sel if self.hist_sel in keys else keys[-1]
        si = keys.index(sel); sd = days[si]
        v = daily.get(sel, [0, 0, 0, 0])
        lab = f"{sd.month}월 {sd.day}일 ({WEEK[sd.weekday()]})" + ("  · 오늘" if sel == keys[-1] else "")
        self.txt(p, ix, ty + 42, inner * 0.55, 22, lab, 12.5, QFont.Weight.Medium, C("#ffffff", 200))
        self.txt(p, ix + inner * 0.45, ty + 38, inner * 0.55, 28, compact(vals[si]) if (v[0] + v[1] + v[2] + v[3]) else "0", 21, QFont.Weight.DemiBold, C("#FF9D78"), Qt.AlignmentFlag.AlignRight)
        self.txt(p, ix, ty + 68, inner, 16, f"입력 {compact(v[0])}  ·  출력 {compact(v[1])}  ·  캐시 {compact(v[2] + v[3])}", 10.5, QFont.Weight.Normal, C("#ffffff", 115))
        # 막대
        gap = 10.0 if n <= 7 else 3.0
        bw = (inner - gap * (n - 1)) / n
        base_y = ty + 146; max_h = 54.0
        p.setPen(Qt.PenStyle.NoPen)
        for i, k in enumerate(keys):
            x = ix + i * (bw + gap)
            h = max(2.5, max_h * vals[i] / mx) if vals[i] > 0 else 2.5
            r = QRectF(x, base_y - h, bw, h)
            if i == si:
                g = QLinearGradient(0, r.top(), 0, r.bottom())
                g.setColorAt(0, C("#FFB594")); g.setColorAt(1, C("#E8825D")); p.setBrush(g)
            elif i == n - 1:
                p.setBrush(C(CORAL, 200))
            else:
                p.setBrush(C(CORAL, 105) if vals[i] > 0 else C("#ffffff", 22))
            p.drawRoundedRect(r, min(3.0, bw / 2), min(3.0, bw / 2))
            if settled:
                self._hit["day_" + k] = QRectF(x - gap / 2, ty + 84, bw + gap, 84)
            show = (n <= 7) or (i % 5 == 4 or i == n - 1)
            if show:
                txt = WEEK[days[i].weekday()] if n <= 7 else str(days[i].day)
                self.txt(p, x - 6, base_y + 4, bw + 12, 14, txt, 9.5, QFont.Weight.Medium if i == si else QFont.Weight.Normal,
                         C("#FFB594", 235) if i == si else C("#ffffff", 105), Qt.AlignmentFlag.AlignHCenter)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing |
                         QPainter.RenderHint.SmoothPixmapTransform)
        now = time.time()
        card = QRectF(M, M, CW, self.ch())
        R = 26
        # 그림자
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(1, 15):
            p.setBrush(QColor(0, 0, 0, int(15 * (1 - i / 15) ** 1.6)))
            p.drawRoundedRect(card.adjusted(-i, -i + 7, i, i + 7), R + i, R + i)
        # 카드 배경
        clip = QPainterPath(); clip.addRoundedRect(card, R, R)
        bg = QLinearGradient(card.topLeft(), card.bottomRight())
        bg.setColorAt(0, QColor(33, 31, 39, 244)); bg.setColorAt(1, QColor(17, 16, 21, 247))
        p.setBrush(bg); p.drawPath(clip)
        p.save(); p.setClipPath(clip)
        glow = QRadialGradient(QPointF(card.right() - 20, card.top() + 10), 230)
        glow.setColorAt(0, C(CORAL, 62)); glow.setColorAt(1, C(CORAL, 0))
        p.setBrush(glow); p.drawRect(card)
        glow2 = QRadialGradient(QPointF(card.left() - 20, card.bottom() + 20), 240)
        glow2.setColorAt(0, QColor(90, 110, 255, 26)); glow2.setColorAt(1, QColor(90, 110, 255, 0))
        p.setBrush(glow2); p.drawRect(card)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(C("#ffffff", 30), 1)); p.drawRoundedRect(card.adjusted(.5, .5, -.5, -.5), R, R)

        x0, W = M + 24, CW - 48
        y0 = M

        # 헤더
        cx, cy = x0 + 9, y0 + 36
        p.setPen(QPen(C(CORAL), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for k in range(8):
            a = k * math.pi / 4
            p.drawLine(QPointF(cx + math.cos(a) * 2.5, cy + math.sin(a) * 2.5),
                       QPointF(cx + math.cos(a) * 8.5, cy + math.sin(a) * 8.5))
        self.txt(p, x0 + 26, y0 + 24, 190, 24, APP_TITLE, 14, QFont.Weight.DemiBold, C("#ffffff", 215))
        # 라이브 점
        live = self.is_working(now)
        pulse = 0.5 + 0.5 * math.sin((now - self.t0) * 3.2)
        dc = QPointF(x0 + W - 52, y0 + 36)
        col = "#5BE08A" if live else "#7d7b86"
        if live:
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(C(col, int(30 + 70 * pulse))); p.drawEllipse(dc, 4 + 5 * pulse, 4 + 5 * pulse)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(C(col)); p.drawEllipse(dc, 3.6, 3.6)
        self.txt(p, x0 + W - 44, y0 + 24, 44, 24, "작업 중" if live else "대기", 11, QFont.Weight.Medium,
                 C("#ffffff", 150), Qt.AlignmentFlag.AlignRight)

        # 시계
        lt = datetime.now()
        h12 = lt.hour % 12 or 12
        ampm = "오전" if lt.hour < 12 else "오후"
        base = y0 + 112
        fa, ft, fs = mkfont(17, QFont.Weight.Medium), mkfont(58, QFont.Weight.Light, -1), mkfont(22, QFont.Weight.Normal)
        p.setFont(fa); p.setPen(C("#ffffff", 140)); p.drawText(QPointF(x0, base - 3), ampm)
        wa = QFontMetricsF(fa).horizontalAdvance(ampm) + 10
        tm = f"{h12}:{lt.minute:02d}"
        p.setFont(ft); p.setPen(C("#ffffff", 250)); p.drawText(QPointF(x0 + wa, base), tm)
        wt = QFontMetricsF(ft).horizontalAdvance(tm) + 6
        p.setFont(fs); p.setPen(C("#FF9D78")); p.drawText(QPointF(x0 + wa + wt, base), f"{lt.second:02d}")
        self.txt(p, x0, base + 12, W, 24,
                 f"{lt.year}년 {lt.month}월 {lt.day}일 {WEEK[lt.weekday()]}요일", 13, QFont.Weight.Normal, C("#ffffff", 140))
        # 현재 사용 중인 모델 (가장 최근 응답의 모델)
        mdl = (self.stats or {}).get("model") if self.active() else None
        if mdl:
            fm = mkfont(10.5, QFont.Weight.DemiBold)
            tw = QFontMetricsF(fm).horizontalAdvance(mdl)
            pw = tw + 28
            pr = QRectF(x0 + W - pw, base + 14, pw, 20)
            live_ = self.is_working(now)
            p.setPen(QPen(C(CORAL, 150), 1)); p.setBrush(C(CORAL, 34)); p.drawRoundedRect(pr, 10, 10)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(C("#FF9D78", 255 if live_ else 150)); p.drawEllipse(QPointF(pr.left() + 10, pr.center().y()), 2.6, 2.6)
            p.setFont(fm); p.setPen(C("#FFC2A8", 235))
            p.drawText(QRectF(pr.left() + 18, pr.top(), pw - 20, 20), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), mdl)
        if self.active():                                           # 모델 알약 위의 꼬마 로봇
            self.draw_mascot_rb(p, x0 + W - 48, base + 14, now)

        # 구분선
        ly = y0 + 160
        p.setPen(QPen(C("#ffffff", 18), 1)); p.drawLine(QPointF(x0, ly), QPointF(x0 + W, ly))

        if not self.active():
            self.paint_onboarding(p, x0, W, ly)
            return

        if self.is_collapsed():                       # 접힌 상태: 시계 + 토글 + 띠광고
            self._hit = {}
            self.draw_banner(p, x0, W, 0)
            self.draw_toggle(p, x0, W, ly)
            return

        # 링 2개
        u = self.usage or {}
        ok_five, ok_week = bool(u.get("five")), bool(u.get("week"))
        rc_y = ly + 76
        for idx, (name, val, has, key) in enumerate((("5시간 한도", self.five, ok_five, "five"),
                                                    ("주간 한도", self.week, ok_week, "week"))):
            cxr = x0 + W * (0.25 if idx == 0 else 0.75)
            self.ring(p, cxr, rc_y, 50, val, has)
            self.txt(p, cxr - 80, rc_y + 66, 160, 22, name, 13.5, QFont.Weight.DemiBold, C("#ffffff", 225), Qt.AlignmentFlag.AlignHCenter)
            rs = (fmt_reset_abs(u[key][1]) if key == "week" else fmt_reset(u[key][1])) if has else "—"
            self.txt(p, cxr - 80, rc_y + 87, 160, 18, rs, 11, QFont.Weight.Normal, C("#ffffff", 120), Qt.AlignmentFlag.AlignHCenter)

        # 토큰 카드: 겹쳐 쌓인 카드 (맨 앞 카드가 넘어가면 뒤 카드가 나타남)
        ty = ly + 192
        th = 198
        self._hit = {}
        found = bool(self.stats and self.stats.get("found"))
        self.draw_card_stack(p, x0, W, ty, th, found)

        # 푸터
        if u.get("ok") is False and u.get("error"):
            msg, mc = "⚠ " + u["error"], C("#FFB36B", 215)
        elif not found and self.stats is not None and not self.demo_mode:
            msg, mc = E("E201"), C("#ffffff", 100)
        elif self.last_usage_ok:
            msg, mc = "", C("#ffffff", 0)          # 정상 상태에서는 하단 안내문을 표시하지 않음
        else:
            msg, mc = "불러오는 중…", C("#ffffff", 90)
        self.txt(p, x0, ty + th + 10, W, 20, msg, 10.5, QFont.Weight.Normal, mc, Qt.AlignmentFlag.AlignHCenter)
        self.draw_banner(p, x0, W, ty + th + 34)
        self.draw_toggle(p, x0, W, ly)


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)      # 트레이로 숨겨도 종료되지 않음 (종료는 메뉴에서)
    app.setStyleSheet(DIALOG_QSS)
    signal.signal(signal.SIGINT, lambda *_: app.quit())      # CMD에서 Ctrl+C 로 깔끔하게 종료
    w = ClaudeWidget(demo="--demo" in sys.argv)

    def _on_exc(et, ev, tb):                                    # 예기치 않은 오류 → 번호를 붙여 안내
        try:
            w.bus.error.emit({"code": error_code_for(et, tb), "detail": f"{getattr(et, '__name__', et)}: {ev}"})
        except Exception:
            pass
        sys.__excepthook__(et, ev, tb)
    sys.excepthook = _on_exc
    threading.excepthook = lambda a: _on_exc(a.exc_type, a.exc_value, a.exc_traceback)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
