# UniQ: 국민대 공지 에이전트

국민대 공지는 30개 게시판에 흩어져 있고(2026-02-01 ~ 04-30, 939건), 자격 조건은 본문, 첨부, 이미지에 섞여 있다. UniQ는 학생 정보를 넣으면 지금 모집 중인 공지 중 지원할 수 있는 것을 조건별 근거(원문 인용)와 함께 보여주는 웹 서비스다.

- 공지를 네 묶음으로 나눈다: 지원할 수 있는 공지, 정보를 더 입력하면 판단할 수 있는 공지, 아직 확인 중인 공지, 조건이 안 맞는 공지.
- 모자란 정보는 되묻는다. 홈에서는 가장 많은 공지를 정리하는 질문 하나를, 상세에서는 그 공지에 필요한 질문을 묻는다.
- 계획에 넣으면 준비할 일을 날짜별로 보여준다.
- 대화 탭의 질의 에이전트가 공지 카드와 판정 엔진을 조회해 답한다.

로그인은 없다. 서버가 익명 id를 발급하고, 실명과 학번은 받지 않는다.

## 무엇이 실시간이고 무엇이 미리 만든 것인가

| 등급 | 뜻 | 모듈 |
|---|---|---|
| 1. 실시간 | 배포 URL에서 실제로 동작한다 | `judge`(판정), `student`(API), `web`(화면), `chat`(대화) |
| 2. 레포 전용 | 코드는 이 레포에 있고, 데모에서는 돌리지 않는다 | `admin`(검토·보정), `interpret`(공지 해석 에이전트), `collector`(수집기) |
| 3. 사전 데이터 | 준비 단계에서 Claude Code로 만들어 `kmu.db`로 가져왔다 | `data` |

- **공지 수집과 해석은 사전 처리다.** 데모 중에 학교 사이트를 수집하거나 공지를 해석하지 않는다. 화면의 카드, 조건, 원문 인용, 할 일은 준비 단계에서 만든 `kmu.db`의 데이터다. 해석 에이전트(2등급)가 만드는 형식 그대로 데이터를 미리 채웠다.
- **"새 공지 확인"은 미리 만든 카드 1건을 그 버튼을 누른 학생에게만 공개한다.** 실시간 수집이 아니다.
- **자격 판정은 규칙 엔진(`app/judge.py`)이 한다.** LLM을 부르지 않는다.
- **LLM(llm-x)은 대화 탭에서만 부른다.** LLM이 멈춰도 목록, 상세, 판정, 계획은 동작하고, 대화 탭만 "잠시 후 다시" 안내를 띄운다. llm-x 키는 서버에만 있다.
- **"오늘"은 `DEMO_TODAY`(2026-03-16)로 고정한다.** 모집 중 여부, 마감, 알림이 모두 이 날짜 기준이다.
- **이미지에만 있는 공지:** 공지 19건의 이미지 25장만 Claude가 미리 읽어 원문으로 저장했다. 읽지 않은 이미지 공지는 조건을 "확인 중"으로 두고 검토 대기열에 넣었다.

## 실행

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # 값을 채운다. .env는 커밋하지 않는다

python -m app.db init                                 # 빈 스키마를 DB_PATH에 만든다. 있는 테이블은 건드리지 않는다
uvicorn app.main:app --reload --port 8000             # 화면(/)과 /api가 한 포트에 열린다
pytest -q
```

환경 변수는 `.env.example`에 있다: `DB_PATH`, `DEMO_TODAY`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_THINKING`, `ADMIN_PASSWORD`. llm-x 키를 비워 두면 대화 탭만 동작하지 않는다.

2등급 코드는 다음 명령으로 돌린다. 데모에서는 돌리지 않는다.

```bash
python -m app.interpret <notice_key>                  # 공지 1건 해석 → card, raw_source, review
python -m app.collector --once --dry-run              # 목록 1회 수집, DB에 쓰지 않고 출력
```

## 데이터

**`kmu.db`와 크롤 데이터(`data/`)는 git에 없다.** 서버에는 git이 아닌 비공개 경로(S3나 scp)로 올린다.
- 이 레포만 받아서 띄우면 DB가 비어 있어 공지 목록도 비어 있다. `tests/test_data.py`는 DB가 없으면 건너뛴다.
- `kmu.db`에는 공지 939건(게시판 30곳), 그중 기회성 공지 149건을 해석한 카드 148건, 원문 저장본, 할 일, 검토 대기열(74건)이 들어 있다. 3/16에 모집 중인 카드는 59건이다.
- 목록에는 팀이 원문과 대조해 맞다고 표시한 카드(`check_ok = 1`)만 나온다. 점검 결과(맞음/점검 건수)가 발표의 정확도 수치다.
- 스키마와 조건 형식은 `SPEC.md` 6절에 있다.

## 구조

```
app/main.py      FastAPI 앱: 화면, /api 라우트 (student)
app/judge.py     판정 엔진. 순수 함수, DB와 LLM을 모른다
app/chat.py      대화 탭의 질의 에이전트, app/llm.py는 llm-x 클라이언트
app/db.py        스키마, 연결, init/load
static/index.html  학생 화면 (빌드 도구 없는 HTML 한 장)
tests/           pytest
SPEC.md          명세. docs/ui-spec.md는 화면 명세
```

2등급 파일(`app/admin.py`, `app/interpret.py`, `app/collector.py`, `static/admin.html`)의 역할은 `SPEC.md` 2절과 8.5~8.7절에 있다.
