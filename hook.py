#!/usr/bin/env python3
"""AI Token Monitoring 연동 도구 (Claude Code 용).

Claude Code 가 실행하는 작은 명령입니다. 화면에는 (상태줄 외에는) 아무것도 출력하지 않고, 토큰을 소비하지 않습니다.

  hook.py statusline   상태줄: 구독 한도(rate_limits)만 꺼내 설정 폴더에 저장 (+ 기존 상태줄 명령이 있으면 그대로 이어서 실행)
  hook.py start        응답 시작 (UserPromptSubmit) → 위젯의 캐릭터가 일하기 시작
  hook.py stop         응답 끝 (Stop / SessionEnd) → 쉼
  hook.py unregister   이 도구가 등록한 연동을 Claude Code 설정에서 제거 (언인스톨 시 사용)

위젯은 이 모듈의 install() / remove() 로 Claude Code settings.json 에 연동을 등록/해제합니다.
- settings.json 은 처음 바꾸기 전에 한 번 백업합니다 (settings.json.aitm-backup).
- 기존 statusLine 이 있으면 지우지 않고 보관했다가 그대로 이어서 실행합니다.
- 다른 훅은 건드리지 않고, 이 도구의 항목(--aitm 표시)만 추가/제거합니다.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

MARK = "--aitm"                                  # 이 도구가 등록한 명령 표시
RL_NAME = "usage_widget_rl.json"                  # 한도 값
STATE_NAME = "usage_widget_state.json"            # 응답 중/쉼 상태
CHAIN_NAME = "usage_widget_chain.txt"             # 기존 상태줄 명령 보관
BACKUP_NAME = "settings.json.aitm-backup"
DEBUG_NAME = "usage_widget_debug.json"            # 진단용: Claude Code 가 보낸 원본 statusLine 입력
HOOK_EVENTS = {"UserPromptSubmit": "start", "Stop": "stop", "SessionEnd": "stop"}


def cfg_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


# ───────────────────────── 실행 쪽 (Claude Code 가 호출) ─────────────────────────
def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, "utf-8")
    os.replace(tmp, path)


def run_statusline() -> None:
    raw = ""
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}
    rl = (data.get("rate_limits") or {}) if isinstance(data, dict) else {}

    try:  # 진단용: rate_limits 유무/최상위 키만 기록 (원본 전체도 보관해서 직접 열어볼 수 있게)
        d = cfg_dir(); d.mkdir(parents=True, exist_ok=True)
        _atomic_write(d / DEBUG_NAME, json.dumps({
            "ts": time.time(),
            "has_rate_limits_key": isinstance(data, dict) and "rate_limits" in data,
            "top_level_keys": sorted(data.keys()) if isinstance(data, dict) else None,
            "rate_limits_value": rl,
            "raw": raw[:20000],
        }, ensure_ascii=False))
    except Exception:
        pass

    def pick(k):
        b = rl.get(k)
        if isinstance(b, dict) and b.get("used_percentage") is not None:
            return [float(b["used_percentage"]), b.get("resets_at")]
        return None

    five, week = pick("five_hour"), pick("seven_day")
    if five or week:
        try:
            d = cfg_dir(); d.mkdir(parents=True, exist_ok=True)
            _atomic_write(d / RL_NAME, json.dumps({"ts": time.time(), "five": five, "week": week}))
        except Exception:
            pass
    try:
        chain = (cfg_dir() / CHAIN_NAME).read_text("utf-8").strip()
    except Exception:
        chain = ""
    if chain:
        try:
            r = subprocess.run(chain, shell=True, input=raw, capture_output=True, text=True,
                               timeout=5, encoding="utf-8", errors="replace")
            sys.stdout.write(r.stdout)
            return
        except Exception:
            pass
    parts = []
    if five:
        parts.append(f"5h {five[0]:.0f}%")
    if week:
        parts.append(f"7d {week[0]:.0f}%")
    sys.stdout.write(" · ".join(parts))


def run_activity(mode: str) -> None:
    sid = "default"
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if isinstance(data, dict) and data.get("session_id"):
            sid = str(data["session_id"])
    except Exception:
        pass
    d = cfg_dir(); d.mkdir(parents=True, exist_ok=True)
    f = d / STATE_NAME
    try:
        st = json.loads(f.read_text("utf-8"))
        sessions = st.get("sessions", {}) if isinstance(st, dict) else {}
    except Exception:
        sessions = {}
    now = time.time()
    sessions = {k: v for k, v in sessions.items()
                if isinstance(v, list) and len(v) == 2 and now - float(v[1]) < 86400}
    sessions[sid] = ["work" if mode == "start" else "idle", now]
    _atomic_write(f, json.dumps({"sessions": sessions}))


# ───────────────────────── 등록 쪽 (위젯이 호출) ─────────────────────────
def command_for(mode: str) -> str:
    """이 도구를 실행하는 명령줄. 설치본(exe)이면 옆의 ubt-hook.exe, 개발 중이면 python hook.py"""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).parent / "hook" / "ubt-hook.exe"
        if not exe.exists():
            exe = Path(sys.executable).parent / "ubt-hook.exe"
        return f'"{exe}" {mode} {MARK}'
    return f'"{sys.executable}" "{Path(__file__).resolve()}" {mode} {MARK}'


def _mine(cmd) -> bool:
    return MARK in str(cmd or "")


def _load(sp: Path) -> dict:
    return json.loads(sp.read_text("utf-8")) if sp.exists() else {}


def _save(sp: Path, settings: dict) -> None:
    _atomic_write(sp, json.dumps(settings, ensure_ascii=False, indent=2))


def _hooks_mine(entries) -> bool:
    return any(_mine(h.get("command")) for e in (entries or []) if isinstance(e, dict)
               for h in (e.get("hooks") or []) if isinstance(h, dict))


def status() -> dict:
    """{'statusline': bool, 'hooks': bool, 'error': str|None}"""
    sp = cfg_dir() / "settings.json"
    try:
        s = _load(sp)
    except Exception as e:
        return {"statusline": False, "hooks": False, "error": str(e)}
    cur = s.get("statusLine")
    hooks = s.get("hooks") if isinstance(s.get("hooks"), dict) else {}
    return {"statusline": isinstance(cur, dict) and _mine(cur.get("command")),
            "hooks": all(_hooks_mine(hooks.get(ev)) for ev in HOOK_EVENTS), "error": None}


def install() -> tuple[bool, str]:
    """상태줄 + 응답 시작/끝 훅 등록. (성공 여부, 메시지)"""
    d = cfg_dir(); sp = d / "settings.json"
    try:
        d.mkdir(parents=True, exist_ok=True)
        s = _load(sp)
    except Exception as e:
        return False, f"settings.json 을 읽지 못했어요: {e}"
    try:
        if sp.exists() and not (d / BACKUP_NAME).exists():
            shutil.copy2(sp, d / BACKUP_NAME)
        cur = s.get("statusLine")
        if not (isinstance(cur, dict) and _mine(cur.get("command"))):
            if isinstance(cur, dict) and cur.get("command"):
                (d / CHAIN_NAME).write_text(cur["command"], "utf-8")          # 기존 상태줄은 보관해서 이어서 실행
            s["statusLine"] = {"type": "command", "command": command_for("statusline")}
        hooks = s.get("hooks") if isinstance(s.get("hooks"), dict) else {}
        for ev, mode in HOOK_EVENTS.items():
            if not _hooks_mine(hooks.get(ev)):
                lst = hooks.get(ev) if isinstance(hooks.get(ev), list) else []
                hooks[ev] = lst + [{"hooks": [{"type": "command", "command": command_for(mode)}]}]
        s["hooks"] = hooks
        _save(sp, s)
    except Exception as e:
        return False, f"설정을 저장하지 못했어요: {e}"
    return True, "연동했어요"


def remove() -> tuple[bool, str]:
    d = cfg_dir(); sp = d / "settings.json"
    if not sp.exists():
        return True, "연동 내용이 없어요"
    try:
        s = _load(sp)
        cur = s.get("statusLine")
        if isinstance(cur, dict) and _mine(cur.get("command")):
            try:
                orig = (d / CHAIN_NAME).read_text("utf-8").strip()
            except Exception:
                orig = ""
            if orig:
                s["statusLine"] = {"type": "command", "command": orig}
            else:
                s.pop("statusLine", None)
            (d / CHAIN_NAME).unlink(missing_ok=True)
        hooks = s.get("hooks") if isinstance(s.get("hooks"), dict) else {}
        for ev in list(hooks):
            keep = []
            for e in (hooks[ev] or []):
                if isinstance(e, dict):
                    hs = [h for h in (e.get("hooks") or []) if not (isinstance(h, dict) and _mine(h.get("command")))]
                    if hs:
                        keep.append({**e, "hooks": hs})
                else:
                    keep.append(e)
            if keep:
                hooks[ev] = keep
            else:
                hooks.pop(ev)
        if hooks:
            s["hooks"] = hooks
        else:
            s.pop("hooks", None)
        _save(sp, s)
    except Exception as e:
        return False, f"연동을 해제하지 못했어요: {e}"
    return True, "연동을 해제했어요"


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "statusline":
        run_statusline()
    elif mode in ("start", "stop"):
        run_activity(mode)
    elif mode == "unregister":
        ok, msg = remove()
        print(msg)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)             # Claude Code 에는 절대 오류를 내지 않음
