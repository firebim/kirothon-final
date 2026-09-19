# 당일 가져가는 것

이 폴더가 주최측 레포에 그대로 들어간다. 코드, 테스트, README는 없다(당일에 만든다).
절차는 `tasks/plan.md`의 "당일 시작 절차"에 있다. 순서만 다시 적는다.

1. 주최측 레포를 clone하고, **`.gitignore`를 먼저 커밋한다**(이 폴더의 것).
2. 이 폴더의 나머지를 레포 루트에 복사하고 커밋, 푸시한다.
   `CLAUDE.md`, `SPEC.md`, `tasks/`, `docs/`, `.claude/settings.json`
3. 커밋하지 않고 폴더에만 둔다(git에 올리지 않는다):
   - `data/kmu.db`, `data/kmu-demo.db` — `data/backup/`에도 복사해 둔다
   - `data/notices/_all.json`
   - `.env` — 키 이름은 `SPEC.md` 4절
4. 이슈 T01~T19를 만든다(`tasks/plan.md`의 "이슈").
5. `.venv`를 만들고, Claude Code를 auto mode로 켜고
   `tasks/plan.md 자동 실행 모드로 끝까지 해`라고 시킨다.

## 9/20 리허설에서 걸렸던 것 (같은 자리에서 또 걸린다)

- **목록이 비면 팀 점검부터.** `kmu.db`는 카드 148건이 모두 미점검(`check_ok` NULL)이라 목록에 아무것도 안 나온다. 점검(6.5의 7번) 전에는 `kmu-demo.db`로 시연한다.
- **대화는 실제 키로 꼭 돌려 본다.** 프롬프트가 조금만 달라도 모델이 도구를 안 부르고 "찾을 수 없어요"만 낸다. 규칙은 SPEC 8.4에 다 적어 뒀다(첫 호출 안내, `found: false` 되돌리기, 오늘 날짜와 `/no_think`, `days_left`, key 없는 `check_eligibility`).
- **`pytest -q`는 종료 코드를 본다.** 출력만 보면 실패를 놓친다.
- **체크포인트 1과 3의 테스트 독립 검토를 빼지 않는다.** 9/20에는 이 검토에서만 실제 결함 5건이 나왔다.
