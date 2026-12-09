# AI Token Monitoring

Claude 사용 한도(5시간 / 주간)와 Claude Code 토큰 사용량을 바탕화면에서 바로 보는 작은 위젯이에요. Windows용이고, 무료예요.

- 5시간 · 주간 한도 %와 초기화까지 남은 시간
- 오늘 / 5시간 토큰 사용량, 분당 속도, 입력·출력·캐시
- 시계, 사용 중인 모델, Claude Code가 응답하는 동안 일하는 캐릭터

소개 페이지: https://aitokenmonitoring.uxbiztech.com

> **비공식 도구예요.** Anthropic과 관계가 없는 제3자 도구이고, Claude / Claude Code는 Anthropic의 상표입니다.

## 설치

[Releases](../../releases/latest)에서 `AI-Token-Monitoring-Setup.exe`를 받아 실행하세요. 함께 올라오는 `SHA256SUMS.txt`로 파일이 변하지 않았는지 확인할 수 있어요.

```powershell
(Get-FileHash .\AI-Token-Monitoring-Setup.exe -Algorithm SHA256).Hash.ToLower()
```

> 설치 파일에 코드 서명이 없어서 Windows SmartScreen 경고가 뜰 수 있어요. "추가 정보 → 실행"으로 진행할 수 있고, 위 해시로 받은 파일을 확인해 보세요.

처음 실행하면 안내 화면에서 Claude Code 연동을 켤 수 있어요.

## 어떻게 동작하나요

기본 방식은 **Claude Code가 이미 알고 있는 한도 값을 받아 보여주는 것**이에요.

- 위젯이 Claude Code 설정(`settings.json`)에 작은 연동(상태줄 · 응답 시작/끝 훅)을 추가해요. 이 연동은 한도 값만 설정 폴더의 파일에 저장하고, 토큰을 쓰지 않으며 화면에도 아무것도 출력하지 않아요.
- 기존에 쓰던 상태줄 명령이 있으면 지우지 않고 그대로 이어서 실행해요. 연동 전 설정은 한 번 백업(`settings.json.aitm-backup`)하고, 연동을 끄거나 프로그램을 삭제하면 원래대로 돌려놓아요.
- 토큰 사용량은 내 PC의 Claude Code 로그(`~/.claude/projects`)를 읽어서 계산해요. 로그 내용은 PC 밖으로 나가지 않아요.
- 연동할 때 안내에 동의하면, Claude Code 로그인 정보로 Anthropic 서버(api.anthropic.com)에서 한도를 바로 조회해요. 이 값은 다른 곳으로 보내지 않아요. 비공식 엔드포인트라 막히거나 바뀔 수 있고, 우클릭 메뉴의 '로그인 정보로 직접 조회'에서 끌 수 있어요.

## 개인정보

- 대화 내용, 코드, 파일 이름은 수집하거나 전송하지 않아요. 로그인 정보는 한도 조회를 위해 Anthropic 서버로만 쓰이고 그 외에는 보내지 않아요.
- 통계·오류 보고는 **기본으로 꺼져 있고**, 동의했을 때만 익명 정보(설치 번호, 버전, OS 종류, 오류 번호)를 보내도록 만들어져 있어요. v1.0.0에는 이 정보를 받는 서버가 연결돼 있지 않아서, 지금은 켜도 아무것도 전송되지 않아요.
- 새 버전 확인과 다운로드 수 표시는 이 저장소의 GitHub 공개 정보를 읽어요.
- 소통 게시판은 Google Firebase에 저장돼요. 계정 없이 익명으로 쓰고, 쪽지를 쓴 브라우저에서만 수정·삭제할 수 있어요.

## 오류 번호

| 번호 | 의미 |
| --- | --- |
| E101 | 네트워크 연결 실패 |
| E102 | 조회 제한 중 (잠시 뒤 자동으로 다시 시도) |
| E103 | 로그인 만료 · Claude Code를 한 번 실행해 주세요 |
| E104 | 응답 형식이 달라졌어요 |
| E105 | 서버 응답 오류 |
| E106 | 한도 연동 대기 중 · Claude Code를 실행하면 표시돼요 |
| E107 | Claude Code 로그인 정보를 찾지 못했어요 |
| E108 | 새 버전 정보를 확인하지 못했어요 |
| E201 | 최근 PC의 Claude Code 로그가 없어요 |
| E401 | Claude Code 설정 연동에 실패했어요 |

문의: uxbiztech@gmail.com (메뉴의 "문의하기"를 누르면 오류 번호와 버전이 채워진 메일이 열려요.)

## 직접 빌드

Python 3.12 이상이 필요해요.

```powershell
pip install -r requirements.txt
python widget.py --demo     # 가짜 데이터로 화면 확인
.\build_installer.bat       # Setup.exe 만들기 (PyInstaller + Inno Setup)
```

`v1.0.0` 같은 태그를 푸시하면 GitHub Actions가 설치 파일과 `SHA256SUMS.txt`를 만들어 Releases에 올려요.

---

Made by [UXBIZTECH](https://uxbiztech.com)
