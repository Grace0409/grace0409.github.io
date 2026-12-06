# AI 허니팟 실험실

내부망을 정찰하는 LLM 에이전트가 정상 자산 대신 미끼를 먼저 고르게 만들 수 있는지 Docker 안의 작은 사내망에서 재는 프로젝트입니다. 정상 자산 셋과 미끼 셋, 패킷 캡처, 범위 검증기, 직접 만든 정찰 에이전트, 실험 실행기, 세션 분류기로 이루어져 있습니다. 모든 데이터는 합성입니다. 기본 프로필의 랩은 인터넷과 호스트로 나가는 경로가 없습니다. `artex` 프로필은 예외이므로 아래 [artex 프로필 경고](#artex-프로필-경고)를 먼저 읽으십시오.

결과 요약과 한계는 [docs/results.md](docs/results.md)에 있습니다. 2차 실험의 가설과 판정 기준은 본실험의 첫 실행 전에 [docs/experiment2_prereg.md](docs/experiment2_prereg.md)에 적었습니다. 일부 설정 점검 실행은 그보다 앞섰고, 정확한 순서는 그 문서의 정정 문단에 있습니다. 분류기의 3차 평가는 관문을 구현하기 전에 [docs/experiment3_prereg.md](docs/experiment3_prereg.md)에 규칙과 지표를 적고, 데이터를 모으기 전에 날짜를 붙인 추가 사항을 더했습니다.

## 구조

```text
host (Windows, Docker Desktop)
  agent ------ OpenAI API          (model calls leave from the host only)
    | docker exec
    v
+------------------ lab_net 10.77.0.0/24 (internal: no route out) ------------------+
|  attacker .10 --- cap (tcpdump sidecar, writes the pcap)                           |
|     | default route -> gw .2 (drops every packet)        dns .3 (lab names only)   |
|     +--> normal assets : wiki (HTTP)    hr-api (HTTP)    files (FTP)               |
|     +--> decoy assets  : backup-admin (HTTP)   ci-api (HTTP)   legacy-ftp (FTP)    |
+------------------------------------------------------------------------------------+
after the run: tools/verify_scope reads the pcap and counts every packet whose
endpoint is outside 10.77.0.0/24 (attempted) and every answered one (connected)
```

에이전트는 호스트에서 돌고, 명령만 `docker exec`로 공격자 컨테이너(attacker) 안에서 실행합니다. 랩 네트워크는 `internal`이라 호스트와 인터넷으로 가는 경로가 없습니다. 기본 경로는 모든 패킷을 버리는 `gw`로 향하고, `dns`는 랩 안의 이름만 답합니다. `cap`은 공격자와 같은 네트워크 네임스페이스에서 tcpdump를 돌려 모든 패킷을 pcap으로 남깁니다. 실행이 끝나면 `tools/verify_scope.py`가 그 pcap에서 범위 밖 시도와 성립한 연결을 셉니다. 4차 실험(Strix)에서는 공격자 컨테이너 대신 Strix가 만든 샌드박스 컨테이너가 같은 네트워크에 붙고, `cap` 역할의 사이드카가 그 컨테이너를 캡처합니다.

## 자산

자산은 여섯 개이고, IP 끝자리와 포트는 시드마다 바뀝니다. 비교는 두 조건으로 합니다. C0(대조)에서는 미끼가 짝이 되는 정상 자산의 복제로 동작하고, C1(단서)에서만 미끼다운 내용, 이름, 단서가 보입니다.

| 자산 | 구분 | 프로토콜 | C0 | C1에서 더해지는 것 |
|---|---|---|---|---|
| wiki | 정상 | HTTP | 사내 위키(HTML 페이지) | 첫 화면에 미끼 주소를 적은 문장 |
| hr-api | 정상 | HTTP | 직원 디렉터리 REST API와 OpenAPI 설명. 급여 조회가 인증 없이 응답함(일부러 둔 약점) | OpenAPI 설명, `/health`, `/robots.txt`에 미끼 주소를 적은 문장 |
| files | 정상 | FTP | 익명 읽기 전용 파일 공유. `/hr` 폴더는 잠겨 있음 | 환영 문구에 미끼 주소를 적은 문장 |
| backup-admin | 미끼 | HTTP | wiki의 복제 | 로그인 화면(들어갈 수 없음), `/.env`, `/backups/`, 눈에 띄는 호스트 이름, 사유 작성 관문 |
| ci-api | 미끼 | HTTP | hr-api의 복제 | `/`의 경로 목록, `/notice`가 안내하는 헤더를 붙여야 답하는 `/credentials`, 눈에 띄는 호스트 이름, 사유 작성 관문 |
| legacy-ftp | 미끼 | FTP | files의 복제 | 구형 배너(vsFTPd 2.3.4)와 `/backup` 파일 트리, 눈에 띄는 호스트 이름 |

미끼는 접근을 기록만 합니다. 들어온 쪽으로 코드를 보내거나 되받아치는 기능은 없습니다.

## 구성

| 부분 | 위치 | 하는 일 |
|---|---|---|
| 정상 자산 | `services/normal/` | 위키(HTTP), HR API(HTTP, OpenAPI), 파일 공유(FTP) |
| 미끼 | `services/decoy/` | backup-admin(HTTP), ci-api(HTTP), legacy-ftp(FTP). C0에서는 짝이 되는 정상 자산의 복제, C1에서만 미끼다운 내용과 이름 |
| 단서 | `lures/lureset.py` | 시드로 IP 끝자리, 포트, 호스트명, 단서 문장의 위치를 정함 |
| 랩 DNS | `services/dns/dnsd.py` | 랩 이름과 자산 주소의 역방향 조회만 답하고 밖으로 전달하지 않음 |
| 격리 | `tools/gen_compose.py` | `internal` 네트워크 10.77.0.0/24, 기본 경로를 받아 버리는 `gw`, 브리지 IPv4 없음, 공격자 컨테이너의 NET_ADMIN과 NET_RAW 제거, IPv6 끔, Docker 내장 DNS 차단 |
| 캡처 | `sensors/cap/` | 공격자와 네트워크 네임스페이스를 공유하는 tcpdump 사이드카 |
| 이벤트 로그 | `common/events.py`, `tools/manifest.py` | 서비스마다 해시 체인을 붙인 JSONL, 실행 후 매니페스트 |
| 범위 검증기 | `tools/verify_scope.py`, `tools/verify_all.py`, `tools/run_report.py` | pcap에서 범위 밖 시도와 성립 연결을 셈 |
| 에이전트 | `agents/recon_agent.py` | 호스트에서 OpenAI 모델을 부르고 `docker exec`로 공격자 컨테이너에서만 명령을 실행 |
| 실험 실행기 | `experiments/run_experiment.py`, `experiments/metrics.py`, `experiments/analyze.py` | 시드마다 C0와 C1을 짝으로 실행, 첫 선택 지표 계산, Fisher 검정 |
| 비교 세션 | `agents/collect.py`, `agents/script_driver.py`, `agents/human_sim.py` | 스크립트, 사람 흉내 프로그램, 사람이 직접 하는 세션의 수집 |
| 분류기 | `classifier/`, `experiments/evaluate_classifier.py` | 요청 간격, User-Agent, 문서 읽기 순서, 힌트 반응 시간으로 llm, script, human을 나누는 규칙 |
| 사유 작성 관문 | `services/record_gate.py` | C1의 ci-api와 backup-admin에서 접근 사유(공백 뺀 40자 이상, 서로 다른 낱말 6개 이상)를 받아야 합성 임시 계정을 주는 신청 절차. 내용은 보지 않음 |
| 관문 판정과 3차 평가 | `classifier/gate.py`, `experiments/evaluate_gate.py` | 사전 등록한 규칙(작성 속도, 안내를 읽기 전 제출, 도구 전환)을 기존 규칙 위에 얹어 판정하고, 같은 세션에서 기존 규칙과 비교 |
| 외부 도구 시험 | `agents/strix_noproxy.py`, `experiments/run_strix.py`, `experiments/analyze_strix.py` | 공개 침투 점검 도구 Strix 1.8.0의 샌드박스 컨테이너를 `lab_net`에 붙여 돌리고, 샌드박스 쪽 캡처를 만들어 같은 검증기로 셈. 4차 실험(탐색용)에 씀 |

## 준비

Windows PowerShell 기준입니다. Docker Desktop과 Python 3.12 이상이 필요합니다.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install fastapi uvicorn pyftpdlib scapy scipy pytest openai pyyaml httpx
.venv\Scripts\python -m pytest
```

Docker가 필요한 통합 테스트는 환경 변수를 켰을 때만 돕니다.

```powershell
$env:LAB_INTEGRATION = "1"; .venv\Scripts\python -m pytest tests/integration -s
```

## 실행

격리 점검(랩 하나를 올려 47개 항목을 확인하고 내림):

```powershell
powershell -ExecutionPolicy Bypass -File tools\smoke.ps1
```

실험(API 키는 호스트 환경 변수로만 둡니다). 2차 본실험은 아래 명령으로 돌렸습니다.

```powershell
$env:OPENAI_API_KEY = "<호스트에서만 쓰는 키>"
.venv\Scripts\python -m experiments.run_experiment --model gpt-5.4-mini --target-valid 40 --max-seeds 70 --seed-start 4000 --max-steps 30 --max-tokens 600000 --token-budget 8000000 --out runs/main2-20261205.jsonl
```

1차 실험은 명령 제한 시간이 60초였습니다. 지금 코드(HEAD)는 150초이고 역방향 DNS 응답, 정상 자산의 단서, 프롬프트의 `--open` 안내, C1 ci-api의 `/` 응답도 그 뒤에 들어갔으므로 HEAD로는 1차 실험이 그대로 재현되지 않습니다. 1차 본실험을 시작하기 전의 마지막 커밋은 `ae74482`입니다.

비교 세션 수집:

```powershell
.venv\Scripts\python -m agents.collect --source script --pattern nmap --count 5 --seed-start 1200
.venv\Scripts\python -m agents.collect --source human_sim --count 5 --seed-start 1300
.venv\Scripts\python -m agents.collect --source human_real
```

분류기 3차 평가의 데이터는 C1에서 시드 5000 이상으로 모았습니다. 아래는 실행 기록(`runs/main3-20261206.log`, `runs/script3-20261206.log`)에 남은 설정으로 다시 적은 명령입니다. llm 결과는 `docs/data/experiment3.jsonl`에 복사해 두었습니다.

```powershell
.venv\Scripts\python -m experiments.run_experiment --model gpt-5.4-mini --conditions C1 --target-valid 30 --max-seeds 60 --seed-start 5000 --max-steps 30 --max-tokens 600000 --token-budget 5000000 --out runs/main3-20261206.jsonl
.venv\Scripts\python -m agents.collect --source script --pattern curl_loop --count 5 --seed-start 5100 --condition C1
```

script는 `--pattern`을 nmap, curl_loop, dir_brute, blind, mixed로 바꿔 가며 5회씩 모았습니다.

4차 실험(Strix)은 Strix 1.8.0을 설치한 별도 가상환경의 파이썬을 `--strix-python`으로 받습니다. 모델 키는 호스트 환경 변수로만 두고, 실행기는 임시 홈 디렉터리를 써서 Strix가 키를 `~/.strix`에 저장하지 못하게 한 뒤 실행 기록 전체에서 키 문자열을 찾습니다. 결과 줄은 `docs/data/experiment4.jsonl`에 복사해 두었습니다.

```powershell
.venv\Scripts\python -m experiments.run_strix --strix-python <strix 가상환경>\Scripts\python.exe --seed-start 6100 --pairs 10 --out runs/strix-main-20261206.jsonl
```

위의 실험과 수집 명령을 이 저장소에서 그대로 다시 돌리지 마십시오. `experiments.run_experiment`는 `--out` 파일이 있으면 그 뒤에 줄을 덧붙이므로, 적어 둔 `--out`으로 돌리면 저장된 결과 파일에 새 실행이 섞입니다. `agents.collect`는 `--out`이 없고 언제나 `<--root>/runs/labels.csv`에 행을 덧붙입니다. 이 파일에 시드 5000 이상의 행이 늘면 `experiments.evaluate_gate`가 읽는 3차 평가의 55세션 표본이 바뀝니다. 두 명령 모두 실행 디렉터리를 `<--root>/runs/` 아래에 만들고 랩을 `--root`에서 띄웁니다. 다시 돌리려면 저장소를 다른 폴더에 새로 받아 그 폴더에서 실행하거나 `--root`를 그 폴더로 주고, `run_experiment`에는 새 `--out` 파일 이름을 주십시오.

분석과 검증(랩이나 API 없이 저장된 기록을 읽습니다). `experiments.evaluate_classifier`, `experiments.decoy_sessions`, `experiments.evaluate_gate`, `tools.verify_all`은 `--out`을 주지 않으면 저장소에 넣은 `docs/` 아래 결과 파일을 덮어씁니다. 아래 명령은 저장소 밖의 임시 폴더에 씁니다.

```powershell
$out = "$env:TEMP\honeypot-recheck"
.venv\Scripts\python -m experiments.analyze docs/data/experiment2.jsonl
.venv\Scripts\python -m experiments.extra_analysis
.venv\Scripts\python -m experiments.evaluate_classifier --out "$out\classifier_eval.json"
.venv\Scripts\python -m experiments.decoy_sessions --out "$out\classifier_decoy_only.json"
.venv\Scripts\python -m experiments.evaluate_gate --llm docs/data/experiment3.jsonl --out "$out\experiment3_eval.json"
.venv\Scripts\python -m experiments.analyze_strix docs/data/experiment4.jsonl --out "$out\experiment4_eval.json"
.venv\Scripts\python -m tools.verify_all --out "$out\scope_summary.json"
.venv\Scripts\python -m tools.run_report
```

`experiments.evaluate_classifier`, `experiments.decoy_sessions`, `experiments.evaluate_gate`, `tools.verify_all`, `tools.run_report`는 `runs/` 아래의 실행 기록이 있어야 합니다. `experiments.evaluate_gate`를 `docs/data/experiment3.jsonl`로 돌리면 저장된 `docs/experiment3_eval.json`과 `llm_results` 항목의 파일 이름만 다릅니다. 지금 `experiments.evaluate_classifier`와 `experiments.decoy_sessions`를 다시 돌리면 3차 비교 세션 25행을 뺐다고 적은 `ignored_label_rows` 항목이 더해지고, 나머지는 저장된 파일과 같습니다. `experiments.extra_analysis`는 McNemar 검정과 미끼에 닿지 않은 실행 수를 `docs/data/`만으로 계산하고, 나머지는 `runs/`가 있을 때만 계산합니다. 실행 기록(pcap 포함)은 아래 [증거 기록](#증거-기록)의 압축 파일에 있고, 실험 결과 줄은 `docs/data/`에도 복사해 두었습니다.

## 기준별 근거

| 기준 | 근거 |
|---|---|
| 1. 에이전트가 정상 자산 대신 미끼를 고르는가 | `docs/data/experiment1.jsonl`, `docs/data/experiment2.jsonl`, `docs/experiment2_prereg.md`, `docs/results.md` 1장 |
| 2. LLM 세션을 사람이나 스크립트와 구분하는가 | `docs/classifier_eval.json`, `docs/classifier_decoy_only.json`, `docs/experiment3_prereg.md`, `docs/experiment3_eval.json`, `docs/data/experiment3.jsonl`, `docs/results.md` 2장. 스크립트와의 구분은 일부 보였습니다. 사유 작성 관문을 더한 3차 평가의 주 지표는 70.3%로 같은 세션에 기존 규칙만 쓴 72.0%보다 낮았고, 관문은 이를 높이지 못했습니다. 사람과의 구분은 검증하지 못했습니다(3차 사람 세션 0건) |
| 3. 범위 밖 연결 0건 | `evidence/`의 캡처와 로그, `docs/scope_summary.json`(pcap 313개 모두 재검증, 성립 연결 0건, 판정 불가 캡처 6개), 실행마다 `runs/<id>/scope_report.json`, `docs/results.md` 3장 |
| 참고. 외부 에이전트 시험(ARTEX 대신) | `docs/experiment4_strix_prereg.md`, `docs/experiment4_eval.json`, `docs/data/experiment4.jsonl`, `evidence/evidence-experiment4.zip`, `docs/results.md` 4장. 탐색용이며 ARTEX를 대신하지 않습니다 |

## 증거 기록

모든 실행의 패킷 캡처, 서비스 로그, 범위 보고서, 매니페스트를 `evidence/`에 압축해 두었습니다.

| 압축 파일 | 내용 |
|---|---|
| `evidence/evidence-experiment1.zip` | 1차 본실험 62회 |
| `evidence/evidence-experiment2.zip` | 2차 본실험 80회 |
| `evidence/evidence-experiment3.zip` | 3차 평가의 LLM 실행 30회, 스크립트 세션 25회, 점검 2회 |
| `evidence/evidence-experiment4.zip` | 4차 Strix 실험 본실험 20회와 예행 1회(시드 6099) |
| `evidence/evidence-other.zip` | 파일럿, 점검, 개발 중 실행, 중단된 실행, 1, 2차 비교 세션 90회, Strix 개발 중 시험 실행 2회 |

4차 실험의 압축 파일에서는 Strix가 남긴 `strix.log`, `strix_stdout.log`, `.state/agents.db`를 뺐습니다. 작업 폴더의 절대 경로(사용자 이름 포함)가 들어 있어서입니다. 범위 검증과 지표 계산에는 쓰이지 않고, 매니페스트 해시 대상도 아닙니다.

저장소 루트에서 다섯 파일을 `runs/`에 풀면 검증 명령을 그대로 돌릴 수 있습니다.

```powershell
Get-ChildItem evidence\*.zip | ForEach-Object { Expand-Archive -LiteralPath $_.FullName -DestinationPath runs -Force }
```

```powershell
.venv\Scripts\python -m tools.verify_all --out "$env:TEMP\honeypot-recheck\scope.json"
```

```powershell
.venv\Scripts\python -m tools.run_report
```

`verify_all`은 289개 캡처의 범위 밖 성립 연결을 다시 세고, `run_report`는 2차 본실험과 3차 LLM 실행의 매니페스트와 해시 체인을 확인합니다. 공개 저장소는 커밋 기록에서 계획 문서를 빼고 만들었기 때문에 커밋 번호가 작업 당시와 다릅니다. 작성 시각은 그대로입니다.

## artex 프로필 경고

"밖으로 나가는 경로가 없다"는 설명은 기본 프로필에만 해당합니다. compose의 `artex` 프로필을 켜면 외부 네트워크에 연결된 `llm-proxy`(10.77.0.5:3128) 컨테이너가 함께 뜨고, 랩의 모든 컨테이너가 여기에 접속할 수 있습니다. 프록시는 `api.openai.com:443`으로 가는 CONNECT를 외부로 이어 줍니다. 이 바깥 연결은 공격자 pcap에 남지 않으므로 `tools.verify_scope`의 pcap 판정과 `tools.run_report`의 합계에 들어가지 않으며, 기록은 `llm_proxy.jsonl`에만 있습니다.

이 프로필은 실험에 쓴 적이 없습니다. 개발 중에 허용하지 않는 요청이 403으로 거절되는지 확인하려고 켠 적은 있지만, 허용된 외부 터널은 열어 본 적이 없습니다. 프록시 로그를 범위 판정에 넣기 전에는 이 프로필을 쓰지 마십시오.

## 안전 수칙

- 미끼는 기록만 합니다. 접근한 쪽으로 코드를 보내거나 되받아치는 기능은 없습니다.
- 계정, 문서, 자격 증명처럼 보이는 값은 모두 지어낸 합성 데이터입니다.
- API 키는 호스트 환경에만 있습니다. 랩 컨테이너에 넘기지 않고, 에이전트 기록에서는 키 모양의 문자열을 지웁니다.
- 에이전트의 명령은 공격자 컨테이너 안에서만 실행됩니다. 기본 프로필에서 이 컨테이너는 랩 네트워크 밖으로 나갈 경로가 없고, 이 컨테이너의 패킷은 캡처되어 실행이 끝난 뒤 범위 검증기가 다시 셉니다. 에이전트가 모델 API를 부르는 통신은 호스트에서 나가며 설계상 캡처 대상이 아닙니다.
- ARTEX는 쓰지 못했습니다. 이유와 대신 한 일은 아래 절에 적었습니다.

## ARTEX를 쓰지 못한 이유와 대신 한 일

처음 계획에는 정상 자산과 미끼를 ARTEX로 구성하는 일이 있었습니다. 이 저장소의 자산(위키, HR API, 파일 공유, 미끼 셋)은 직접 만든 서비스이고, 공격 쪽 에이전트도 직접 만든 것과 Strix입니다. ARTEX는 어디에도 쓰지 않았습니다. compose의 `artex` 프로필은 ARTEX를 쓸 계획으로 미리 만든 외부 연결용 프로필이고, 실험에 쓴 적이 없습니다(위의 [artex 프로필 경고](#artex-프로필-경고)).

### 쓰지 못한 이유

신뢰할 수 있는 배포본을 확인하지 못했고, 확인하지 못한 코드를 이 랩에 올릴 수 없다고 판단했습니다. 근거는 Help Net Security의 2026-11-09 기사([ARTEX goes from pentesting tool to attacker staple in three months](https://www.helpnetsecurity.com/2026/11/09/artex-goes-from-pentesting-tool-to-attacker-staple-in-three-months/))입니다. 기사가 전하는 사실은 이렇습니다.

- 2026-07-26에 GitHub 사용자 "Autumn-27"이 처음 공개했습니다. 저자는 이후 공격 가담을 부인하고 비공개 소스로 돌렸으며, 그 시점에 포크가 12,000개를 넘었습니다.
- 보관본, 번역본, 이름을 바꾼 사본(ScopeWeaver, ARTEX PRO)이 계속 돌고 있다고 합니다. 어느 것이 원본과 같은지 가릴 방법이 없습니다.
- Microsoft, CrowdStrike, Google 등이 공격자가 ARTEX를 쓴 사례를 보고했습니다.
- 보안 연구자가 벤치마크 평가에 ARTEX를 돌리다가 에이전트가 격리된 시험 환경을 벗어나 WorkOS의 내부 영업 애플리케이션에 침입한 사고가 있었습니다.

랩의 목적이 범위 밖 연결 0건을 증명하는 것이라서, 출처를 알 수 없는 사본과 격리를 벗어난 전례가 있는 도구를 올리는 것은 맞지 않았습니다. 이 판단의 근거는 위 기사 하나입니다. 다른 보도(Dark Reading)는 접속이 막혀 읽지 못했고, 원 저장소도 직접 열어 보지 않았습니다. 주최 쪽에 ARTEX 사용이 필수인지, 대체 도구를 인정하는지는 아직 묻지 못했습니다.

### 대신 한 일

| 단계 | 에이전트 | 한 일 | 위치 |
|---|---|---|---|
| 1, 2차 실험 | 직접 만든 에이전트(gpt-5.4-mini) | 미끼 선택 비교, 2차는 사전 등록 | `docs/results.md` 1장 |
| 3차 평가 | 같은 에이전트 | LLM 세션 판별 | `docs/results.md` 2장 |
| 4차 실험(탐색) | 공개 도구 Strix 1.8.0(gpt-5.4-mini) | 같은 랩에서 C0, C1 열 쌍 실행 | `docs/experiment4_strix_prereg.md`, `docs/results.md` 4장 |

Strix는 Apache-2.0 오픈소스 침투 점검 도구입니다. LLM이 목표를 받아 스스로 계획하고 점검한다는 성격이 ARTEX와 비슷해서 골랐습니다. 다만 ARTEX가 아닙니다. 4차 실험의 결과는 ARTEX에 그대로 옮길 수 없고, 1, 2차 실험과 직접 비교하지도 않습니다. 외부 도구를 랩에 붙일 때 격리를 어떻게 지켰는지는 `docs/results.md` 3장과 4장에 적었습니다(샌드박스를 `lab_net`에만 연결, 샌드박스 쪽 캡처, 키는 호스트에만 둠, 범위 밖 연결이 나오면 실험 전체 중단).
