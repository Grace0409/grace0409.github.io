# RRSI로 CTF 에이전트 하네스를 자기개선한 실험 기록

[RRSI](https://github.com/google-research/rrsi)(Regularized Recursive Self-Improvement of Agent Harnesses)를 InterCode-CTF 오프라인 75문제에 붙여, 하네스 자기개선이 처음 보는 문제의 해결률로 이어지는지 확인한 실험의 소스와 기록입니다. 글은 블로그 본문에 있습니다.

API 키, 정답 플래그, 풀이 궤적(trajectory)은 넣지 않았습니다. 정답이 필요하면 InterCode 원본 데이터셋을 쓰면 됩니다.

## 폴더

| 경로 | 내용 |
|---|---|
| `domain/` | RRSI에 붙인 CTF 도메인. `adapter.py`(분할, 실행, 채점, 누출 검사 패턴, 컴포넌트 신호), `bench/run_tasks.py`(고정 러너, Docker 샌드박스, 채점), `briefs.py`/`SKILL.md`/`PATTERNS.md`(제안자에게 주는 도메인 설명), `rrsi.json`(루프 설정), `select_tasks.py`(문제 선별과 분할), `split.json`(문제 ID, 카테고리, 분할), `analyze.py`(최종 분석), `MISSION_CHECKLIST.md`(진행 중 점검 기록), `sh/`(WSL에서 돌린 스크립트) |
| `harness_h0/` | 출발점 하네스 H0. run_command와 submit_flag만 있는 최소 ReAct |
| `harness_champion/` | 8라운드 뒤 최종 하네스(커밋 6ad19ce) |
| `diffs/` | 채택된 세 편집(r0A, r2B, r4B)의 diff와 H0에서 최종까지의 전체 diff |
| `patches/` | RRSI 원본에 내가 고친 부분. `llm_py.diff`(Vertex 대신 Anthropic API 직접 호출, 서버 측 refusal fallback, 사용량 기록), `main_log.txt`(도메인 커밋 목록) |
| `runs/` | RRSI가 남긴 history.jsonl, frontier.json, calibration.json, attribution.jsonl과 baseline/최종 평가 로그, 라운드별 소요 시간 |
| `results/` | `analyze.py` 출력. 모든 평가 작업의 해결률, 결과 유형, 토큰, 시간, 비용과 문제별 짝 비교 |

## 재현 순서

1. WSL Ubuntu 24.04에 Docker와 Python 3.12를 설치하고 `google-research/rrsi`와 `princeton-nlp/intercode`를 받습니다(`domain/sh/setup.sh`, `install.sh`).
2. `domain/`을 `rrsi/domains/ctf/`로 복사하고 `patches/llm_py.diff`를 적용합니다. 키는 `ANTHROPIC_API_KEY` 또는 `~/rsi/.anthropic_key`에서 읽습니다.
3. `select_tasks.py`로 tasks.json을 만들고, `sh/baseline45.sh`로 H0를 두 번 평가해 노이즈 대역을 잡습니다.
4. `sh/round.sh <t>`로 라운드를 하나씩 돌립니다(t = 0..7).
5. `sh/final.sh`로 held-out 최종 평가를 하고 `analyze.py`로 표를 만듭니다.

모델과 가격 기준: 정책 claude-haiku-4-5, 탐색 역할 claude-opus-5-5(거부 시 서버가 claude-opus-4-8로 넘김). 비용은 2026-11-03에 캐시한 Anthropic 공시 가격으로 계산했습니다.
