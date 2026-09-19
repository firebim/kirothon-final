# 실행 기록

자동 실행 모드에서 메인 세션이 채운다. 규칙은 `tasks/plan.md`의 "자동 실행 모드"에 있다.

## 요약

## 진행

<!-- 한 줄씩 시간순: `HH:MM T04 완료 (23분)`, `HH:MM Checkpoint 1 통과: pytest 41 passed` -->
- 23:54 시작. 이슈 #1~#19는 이미 있었다. `.env`, `data/kmu.db`, `data/kmu-demo.db`, `data/notices/_all.json` 확인
- 23:56 T01 완료 (3분). 임시 DB에 init, load 두 번 → 939행, 미리 만든 `kmu.db`의 notice 939행과 글자 그대로 같다
- 23:57 T02 완료 (4분). 가져온 `kmu.db`로 통과(당일 관문). `KMU_RELEASE=1`은 "148 cards still need the team check"로 실패(맞음), `kmu-demo.db`는 통과, quote 하나를 바꾼 사본은 실패
- 00:02 T03 완료 (5분)
- 00:02 Checkpoint 0 통과: pytest 13 passed, 1 skipped. `GET /` 200, `/api/config` → today 2026-03-16, sources 30, 추천 질문 6개. headless Chrome(500px)으로 스플래시·홈 틀·탭바·배너·토스트·다크 모드를 찍어 `01-splash.png`, `06-home.png`와 비교
- 00:06 T12 완료 (2분, D 레인). main에 합침. pytest 26 passed
- 00:09 T04 완료 (5분, B 레인). main에 합침. pytest 99 passed. A 레인 T06, B 레인 T05 시작
- 00:13 T05 완료 (3분, B 레인). main에 합침. pytest 121 passed
- 00:17 T06 완료 (7분, A 레인). main에 합침. pytest 207 passed. A 레인 T07, D 레인 T13 시작. C 레인에 API가 main에 있다고 알림
- 00:22 T07 완료 (4분, A 레인). main에 합침. pytest 226 passed. A 레인 T08 시작

## 막힘

<!-- 작업 id, 무엇이 막혔나, 시도한 것, 사람이 정할 것 -->

## 사람 확인 대기

<!-- 작업 id 또는 체크포인트, 확인할 것 -->
- T12: 실제 키로 질문 하나 보내기는 Checkpoint 3의 `/api/chat` 확인으로 대신한다
- T03 / Checkpoint 0: 실제 브라우저로 스플래시, 탭바, 다크 모드를 눈으로 본다

## 추측

<!-- 작업 id, spec의 어느 절, 무엇을 어떻게 추측했나 -->
- 순서: plan "당일에 달라지는 것"의 "T01 직후에 T02를 가져온 DB로 돌린다"를 따라 T02를 Phase 0에서 메인 세션이 했다. A 레인은 T06부터 한다
- T03: 온보딩 자리는 제목과 "내 기회 찾기" 버튼만 둔 자리표시로 두고, 버튼이 홈으로 간다(탭바 확인용). T09가 바꾼다
- T12 (8.4): `data: [DONE]` 없이 스트림이 끝나면 받은 만큼 돌려준다(잘린 답은 에이전트 루프의 깨진 JSON 재시도로 간다). `LLM_BASE_URL`이 비어도 키가 빈 것과 같은 `RuntimeError`. 토큰 이벤트가 안 오면 토큰 수 0. 호출 하나의 httpx 타임아웃 60초. 동시 실행 3개 세마포어는 T14로 미뤘다
- T04 (8.1): `judge_card`는 `conditions`를 리스트나 DB의 JSON 문자열로 받는다. 구간 끝이 같으면 하나만 쓰는 규칙을 평점 구간에도 적용. `grade`의 null 끝은 제한 없음으로 봤다(6.2는 `admission_year`만 말함). 어학 되묻기 문구는 SPEC 글자 그대로라 "IELTS이나"처럼 조사가 안 맞을 수 있다(지금 DB에는 어학 조건이 없다). 모르는 type은 `ValueError`
- T05 (8.1): `ask`는 호출하는 쪽이 보이는 카드만 목록 순서로 넘긴다고 본다(순수 함수 유지). 경계값은 `missing` 행의 기준값에서만 뽑는다. 좁힌 뒤 빈 선택지는 뺀다. 알림은 할 일마다 `today` 하나, 카드마다 `deadline` 하나
- T06 (7): 학생 정보 검증에서 `income_bracket` 같은 키의 구간 끝이 정수인지, `grad_year`가 정수인지는 보지 않는다(7절은 `semesters`, `topik`만 정수만 받는다고 적었다). `student.created_at`은 초까지의 로컬 ISO 시각
- T07 (7): `/api/judge`와 원문 시트의 범위는 목록에 보이는 카드다(대화 도구의 넓은 범위가 아니다). `/api/judge` 응답 항목에 `key`를 더하지 않았다(7절 모양 유지)

## spec 수정

<!-- 작업 id, 고친 절, 무엇을 왜 -->
- T06, 7절 학생 정보 검증: 숫자가 아닌 키(`status`, `grad_term`, `major`, `interests`, `langs`, `history`)의 null은 422. 구간 값은 `min`, `max` 둘 다 있어야 한다. 규칙이 없어 추측해야 했던 곳이다
- T06, 8.2 `alt`: 마감이 같으면 `key` 오름차순으로 앞의 것
- T07, 7절 원문 시트: 구간은 위치 순서, 같은 구간은 한 번. 목록에 없는 카드는 404
- T07, 7절 새 문단 "가정 판정 (`POST /api/judge`)": 응답은 `notice_keys` 순서의 판정 배열, `overrides`는 생략 가능, 검증 실패 422, 목록에 없는 key는 404. 404는 계약에 없던 오류 경우지만 응답 모양은 그대로이고 화면이 쓰지 않는 API라 받아들였다
