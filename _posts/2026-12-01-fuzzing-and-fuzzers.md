---
title: "퍼징의 종류와 AFL++, libFuzzer, Jackalope 비교"
description: 퍼징의 기본 루프와 분류를 정리하고 세 퍼저를 비교한 뒤, libFuzzer로 심어 둔 힙 오버플로를 찾아봤습니다.
date: 2026-12-01 16:00:00 +0900
category: tech-docs
tags: [fuzzing, aflplusplus, libfuzzer, jackalope]
---

퍼징은 이름은 자주 들었지만 무엇을 어떻게 돌리는 것인지 설명하려면 막막한 주제였습니다. 그래서 개념과 분류를 먼저 정리하고, 자주 언급되는 퍼저 세 개(AFL++, libFuzzer, Jackalope)를 공식 문서와 README 기준으로 비교했습니다. 뒤쪽에는 libFuzzer를 직접 돌린 결과를 붙였습니다.

## 퍼징의 뜻

퍼징(fuzzing)은 프로그램에 비정상적이거나 예상 밖인 입력을 대량으로 넣으면서 크래시, 멈춤, 메모리 오류 같은 이상 동작을 찾는 테스트 기법입니다. 사람이 입력을 하나씩 설계하는 대신 기계가 입력을 계속 만들어 넣고, 문제가 생긴 입력을 모아 줍니다.

Google의 fuzzing 저장소 문서는 퍼징을 반복이 많이 필요한 탐색 알고리즘으로 설명합니다. 가능한 입력이 워낙 많기 때문에 얼마나 빨리 많이 실행하는지, 그리고 어느 쪽을 더 파고들지 어떻게 정하는지가 퍼저의 성능을 가릅니다.

C/C++로 작성한 파서나 디코더처럼 메모리 손상 버그가 나오기 쉬운 코드에 잘 맞습니다. AddressSanitizer(ASan)를 함께 켜면 겉으로는 멀쩡히 지나갔을 힙 오버플로도 크래시로 드러납니다.

## 기본 루프

커버리지를 쓰는 퍼저는 대체로 아래 순서를 반복합니다.

```text
1. 코퍼스에서 입력을 하나 고른다
2. 입력을 변이시킨다 (비트 뒤집기, 삽입, 삭제, 이어 붙이기 등)
3. 타깃을 실행하고 지나간 코드 경로를 기록한다
4. 새 경로가 나왔으면 그 입력을 코퍼스에 추가한다
5. 크래시가 났으면 입력을 따로 저장한다
6. 1번으로 돌아간다
```

처음에 넣어 주는 정상 입력 모음을 시드 코퍼스라고 부릅니다. 새 경로를 연 입력이 코퍼스에 쌓이므로, 시간이 갈수록 더 깊은 코드에 닿는 입력을 재료로 쓰게 됩니다.

## 퍼저의 분류

분류 기준은 자료마다 조금씩 다릅니다. 대상을 얼마나 아는지, 입력을 어떻게 만드는지 두 축으로 나누면 덜 헷갈립니다.

### 대상에 대한 정보

- 블랙박스: 내부를 보지 않고 응답, 크래시 여부, 응답 시간처럼 밖에서 보이는 반응만 확인합니다. 준비가 쉬운 대신 어느 코드까지 실행됐는지 알 수 없습니다.
- 그레이박스: 타깃을 계측해 어느 분기를 지났는지 같은 가벼운 실행 정보를 받습니다. 아래에서 다루는 세 도구가 여기에 속합니다.
- 화이트박스: 심볼릭 실행이나 제약 풀이로 특정 경로를 지나는 입력을 계산합니다. 경로를 정확히 겨냥할 수 있지만 분석 비용이 큽니다.

도구 설명에서 블랙박스 바이너리라고 쓰면 대개 소스 코드가 없다는 뜻입니다. 소스가 없어도 바이너리를 계측해 커버리지를 받으면 방식은 그레이박스에 해당합니다.

### 입력을 만드는 방법

- 변이 기반: 기존 입력을 조금씩 바꿔 새 입력을 만듭니다. 입력 문법을 몰라도 시작할 수 있습니다.
- 생성 기반: 문법이나 포맷 명세를 바탕으로 입력을 처음부터 만듭니다. 프로토콜이나 복잡한 파일 포맷처럼 형식이 까다로운 대상에 유리합니다.

### 커버리지 기반 퍼징

커버리지 기반 퍼저는 입력마다 실행된 코드 경로(주로 엣지)를 기록하고, 새 경로를 연 입력을 남겨 변이를 이어 갑니다. AFL이 대표적인 예이고 AFL++, libFuzzer, Jackalope도 모두 이 방식을 씁니다.

### 구조 인식 퍼징

압축 데이터나 PNG처럼 헤더와 체크섬이 맞아야 하는 입력은 바이트를 무작위로 바꾸면 대부분 파싱 단계에서 거절됩니다. google/fuzzing 저장소의 structure-aware fuzzing 문서는 커스텀 변이기로 이 문제를 푸는 방법을 보여 줍니다. 입력을 파싱해 구조 단위로 바꾼 다음 다시 직렬화하는 방식입니다. protobuf로 입력 구조를 정의하는 libprotobuf-mutator도 같은 계열입니다. 문서는 입력 형식마다 손으로 해야 하는 작업이 꽤 많다는 점도 함께 적고 있습니다.

## AFL++

[AFL++](https://github.com/AFLplusplus/AFLplusplus)는 Michal Zalewski가 처음 만든 AFL(american fuzzy lop)에서 갈라져 나온 커뮤니티 포크입니다. README는 Google의 AFL보다 속도가 빠르고 변이와 계측 방식이 다양하다고 소개합니다.

- 소스가 있으면 LLVM이나 GCC 플러그인으로 컴파일할 때 계측합니다.
- 소스가 없으면 QEMU 모드나 Frida 모드를 씁니다. QEMU 모드는 Linux 프로그램이 기본 대상이고, Wine과 함께 Win32 PE 바이너리를 돌리는 방법도 있습니다. Frida 모드는 macOS에서도 동작합니다. Linux가 아닌 타깃에는 Unicorn 모드를 권합니다.
- 문서에 따르면 QEMU와 Frida 모드는 컴파일 계측보다 대략 2~5배 느립니다.
- 퍼시스턴트 모드는 프로세스를 매번 새로 띄우지 않고 한 프로세스 안에서 입력만 바꿔 반복 실행합니다. 바이너리 전용 퍼징에서는 속도 차이가 커서, 가능하면 쓰라고 권합니다.
- CmpLog는 Redqueen에서 착안한 비교 값 기록 기능입니다. 타깃이 입력과 비교하는 값을 모아 변이에 반영하므로, 매직 넘버 검사처럼 무작위 변이로 맞추기 어려운 조건을 넘는 데 도움이 됩니다.
- AFLfast 계열의 파워 스케줄로 어떤 시드에 시간을 더 쓸지 정합니다.
- 커스텀 변이기 API가 있고, 저장소에 문법 변이기(Grammar Mutator, GramaTron)와 libprotobuf 예제 등이 들어 있습니다.

소스가 있을 때의 기본 사용법은 계측 컴파일러로 빌드한 다음 `afl-fuzz`에 시드 디렉터리(`-i`)와 출력 디렉터리(`-o`)를 넘기는 것입니다.

```bash
afl-clang-fast -o target target.c
afl-fuzz -i seeds -o findings -- ./target @@
```

타깃이 파일을 읽는다면 `@@` 자리에 AFL++가 만든 입력 파일 이름이 들어갑니다. 표준 입력을 읽는 타깃은 `@@`를 빼면 됩니다. 발견한 크래시와 멈춤 입력은 출력 디렉터리 아래 `crashes/`, `hangs/`에 쌓입니다. 인스턴스를 여러 개 돌릴 때는 sanitizer를 켠 인스턴스를 종류마다 하나만 두라고 문서에서 권합니다. sanitizer는 CPU와 메모리를 많이 쓰고, 다른 인스턴스가 찾은 입력은 동기화되어 넘어오기 때문입니다.

## libFuzzer

libFuzzer는 LLVM의 인프로세스 커버리지 기반 퍼징 엔진입니다. 퍼징용 함수 하나를 정해 두면 같은 프로세스 안에서 입력을 바꿔 가며 계속 호출합니다. 함수의 형태는 다음과 같이 정해져 있습니다.

```cpp
extern "C" int LLVMFuzzerTestOneInput(const uint8_t *Data, size_t Size) {
  DoSomethingWithData(Data, Size);
  return 0;
}
```

빌드할 때 `-fsanitize=fuzzer`를 주면 커버리지 계측과 엔진 링크가 함께 이루어지고, 보통 `-fsanitize=address`와 `-g`를 같이 씁니다. 타깃을 다시 컴파일해야 하므로 소스가 필요합니다. 이 함수 규약 자체는 libFuzzer에 묶여 있지 않아서, 한 번 작성한 타깃을 AFL 같은 다른 엔진에서도 쓸 수 있습니다.

알아 둘 점이 하나 있습니다. LLVM 문서에 따르면 원래 개발자들은 libFuzzer 개발을 멈추고 Centipede라는 다른 퍼징 엔진으로 옮겨 갔습니다. 중요한 버그는 계속 고치지만 큰 새 기능은 기대하지 말라고 안내합니다.

## Jackalope

[Jackalope](https://github.com/googleprojectzero/Jackalope)는 Google Project Zero 저장소에 공개된, 블랙박스 바이너리용 커버리지 기반 퍼저입니다. Windows, macOS, Linux, Android를 지원합니다. README는 커버리지 기반 퍼저 상당수가 소스 코드를 요구하고, 바이너리만으로 되는 도구는 특히 Windows와 macOS에서 드물며 고쳐 쓰기도 쉽지 않다는 점을 개발 배경으로 듭니다.

- 기본 계측은 바이너리 계측 라이브러리인 TinyInst가 맡습니다. Linux에는 소스가 있을 때 쓰는 Sanitizer Coverage 모드가 따로 있습니다.
- 범용 바이너리 변이기와 문법 기반 변이 엔진이 들어 있습니다. README에는 고급 변이 전략은 아직 포함하지 않는다고 적혀 있습니다.
- Fuzzer 클래스를 상속해 변이기, 입력 전달 방식, 계측을 교체할 수 있습니다.
- 한 대에서는 스레드 수 옵션으로 병렬 실행합니다. 여러 대라면 서버 프로세스를 띄우고 워커가 접속하며, 서버가 샘플과 크래시, 커버리지를 모아 나눠 줍니다.

README에 실린 Windows 예시 명령은 다음과 같습니다.

```text
fuzzer.exe -in in -out out -t 1000 -delivery shmem -instrument_module test.exe
  -target_module test.exe -target_method fuzz -nargs 1 -iterations 10000
  -persist -loop -cmp_coverage -- test.exe -m @@
```

입력은 공유 메모리로 전달하고 `test.exe` 모듈에서 커버리지를 수집합니다. `fuzz` 함수는 퍼시스턴트 루프 안에서 최대 10000번까지 반복 호출됩니다. `-cmp_coverage`는 여러 바이트를 한꺼번에 비교하는 조건을 풀기 위한 옵션입니다. 대상 모듈과 함수를 직접 지정하기 때문에 소스가 없어도 함수 단위로 퍼징할 수 있습니다.

## 비교

| 항목 | AFL++ | libFuzzer | Jackalope |
|---|---|---|---|
| 실행 단위 | 프로그램 전체 또는 퍼시스턴트 루프 | 퍼징 타깃 함수 | 프로그램 전체 또는 지정한 함수의 루프 |
| 소스 코드 | 있으면 컴파일 계측, 없어도 가능 | 필요 | 없어도 가능 |
| 계측 | LLVM, GCC, QEMU, Frida, Unicorn 등 | Clang의 SanitizerCoverage | TinyInst, Linux는 SanitizerCoverage도 가능 |
| 주요 환경 | Linux 중심, macOS 지원 | libFuzzer가 포함된 Clang | Windows, macOS, Linux, Android |
| 변이 확장 | 커스텀 변이기 API | 커스텀 변이기, libprotobuf-mutator | 클래스 상속, 문법 변이 엔진 |
| 병렬 실행 | 여러 인스턴스 동기화 | `-jobs`, `-workers` | 스레드, 서버와 워커 |

환경 항목은 제가 읽은 문서 범위에서 정리했습니다. 실제로 쓸 때는 각 저장소의 최신 설치 문서를 확인하는 편이 안전합니다.

## 퍼징 타깃의 조건

도구만큼 타깃을 어떻게 작성하는지도 중요합니다. google/fuzzing의 good fuzz target 문서에서 눈에 띈 항목을 추렸습니다.

- 빈 입력, 큰 입력, 깨진 입력을 모두 받아도 정상 종료해야 합니다. 입력에 따라 `exit()`나 `abort()`를 부르면 안 됩니다.
- 같은 입력에는 같은 동작을 해야 합니다. 입력과 무관한 난수는 퍼징 효율을 떨어뜨립니다.
- 빨라야 합니다. 문서는 좋은 타깃이 보통 코어당 초당 1000회 이상 실행되고, 초당 10회 미만이면 문제를 의심하라고 설명합니다.
- 범위가 좁아야 합니다. 여러 포맷을 처리하는 코드는 포맷마다 타깃을 나눕니다.
- 작은 시드 코퍼스를 함께 관리합니다. 버그를 일으켰던 입력은 코퍼스에 넣어 회귀 테스트로 씁니다.
- 디버그 출력이나 디스크 접근 같은 I/O는 줄입니다.

## libFuzzer 실습

libFuzzer 튜토리얼의 `fuzz_me.cc`와 같은 구조의 예제를 만들었습니다. 입력이 `FUZ`로 시작하면 `data[3]`까지 읽는데, 길이가 정확히 3이면 범위를 벗어납니다.

```cpp
#include <cstddef>
#include <cstdint>

static bool FuzzMe(const uint8_t *data, size_t size) {
  return size >= 3 && data[0] == 'F' && data[1] == 'U' &&
         data[2] == 'Z' && data[3] == 'Z';  // size == 3이면 범위 밖 읽기
}

extern "C" int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
  FuzzMe(data, size);
  return 0;
}
```

환경은 WSL의 Ubuntu 24.04, clang 18.1.3입니다. 시드 코퍼스 없이 시작했고, 결과를 다시 확인할 수 있게 난수 시드를 고정했습니다.

```bash
clang++ -g -fsanitize=address,fuzzer fuzz_me.cc -o fuzz_me
./fuzz_me -seed=1 -print_final_stats=1
```

출력에서 흐름이 보이는 줄만 남기면 다음과 같습니다. 중간은 `...`로 줄였고 파일 경로는 짧게 바꿨습니다.

```text
INFO: Seed: 1
#2      INITED cov: 3 ft: 3 corp: 1/1b exec/s: 0 rss: 31Mb
#9      NEW    cov: 4 ft: 4 corp: 2/4b lim: 4 exec/s: 0 rss: 31Mb L: 3/3 MS: 2 CrossOver-InsertByte-
#3073   NEW    cov: 5 ft: 5 corp: 3/7b lim: 33 exec/s: 0 rss: 32Mb L: 3/3 MS: 4 CrossOver-InsertByte-ChangeByte-CopyPart-
#12439  NEW    cov: 6 ft: 6 corp: 4/10b lim: 122 exec/s: 0 rss: 32Mb L: 3/3 MS: 1 CMP- DE: "U\000"-
#142090 NEW    cov: 7 ft: 7 corp: 5/128b lim: 1410 exec/s: 0 rss: 42Mb L: 118/118 MS: 1 InsertRepeatedBytes-
...
#142748 REDUCE cov: 7 ft: 7 corp: 5/16b lim: 1410 exec/s: 0 rss: 42Mb L: 6/6 MS: 2 ShuffleBytes-EraseBytes-
==959==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x50200035b713 ...
READ of size 1 at 0x50200035b713 thread T0
0x50200035b713 is located 0 bytes after 3-byte region [0x50200035b710,0x50200035b713)
SUMMARY: AddressSanitizer: heap-buffer-overflow fuzz_me.cc:6:28 in FuzzMe(unsigned char const*, unsigned long)
MS: 1 EraseBytes-; ...
FUZ
artifact_prefix='./'; Test unit written to ./crash-0eb8e4ed029b774d80f2b66408203801cb982a60
stat::number_of_executed_units: 143459
```

`cov`가 3에서 7까지 한 칸씩 늘어난 부분은 길이 검사와 `F`, `U`, `Z` 비교를 차례로 통과한 결과로 읽힙니다. 12439번째 줄의 `CMP`는 타깃이 비교하던 값을 libFuzzer가 가져와 변이에 썼다는 표시입니다. 흥미로운 지점은 142090번째 실행입니다. 이때 `cov`는 이미 7이 됐지만 입력 길이가 118바이트라서 `data[3]`은 범위 안이었고, 크래시가 나지 않았습니다. 이후 libFuzzer가 같은 커버리지를 유지하는 더 짧은 입력으로 줄여 나갔고(`REDUCE`), 길이가 3이 되는 순간 ASan이 잡았습니다. 남은 크래시 입력은 딱 `FUZ`였습니다!

시드를 1부터 5까지 바꿔 가며 크래시까지 실행한 횟수도 확인했습니다. 시드마다 두 번씩 돌렸고 횟수가 같게 나왔습니다.

| 시드 | 크래시까지 실행 횟수 | 크래시 입력 |
|---|---|---|
| 1 | 143,459 | `FUZ` |
| 2 | 12,678 | `FUZ` |
| 3 | 29,102 | `FUZ` |
| 4 | 38,560 | `FUZ` |
| 5 | 21,601 | `FUZ` |

길이를 3으로 정해 놓고 세 바이트를 완전히 무작위로 뽑아도 맞을 확률은 약 1,677만분의 1(256의 세제곱분의 1)입니다. 이번 실행에서는 가장 오래 걸린 시드도 15만 번 안에 찾았습니다. 한 글자를 맞힐 때마다 입력을 저장해 두는 커버리지 피드백의 차이입니다. 다만 아주 작은 예제라서 실제 라이브러리의 성능을 짐작하는 근거로 삼기는 어렵습니다.

## 대규모 운영 도구

google/fuzzing 저장소의 관련 프로젝트 목록에는 대규모 퍼징 인프라인 ClusterFuzz, 오픈소스를 위한 지속적 퍼징 서비스 OSS-Fuzz, 퍼저 벤치마크 서비스 FuzzBench가 있습니다. 이 셋은 이번에 직접 써 보지는 않았습니다. 참고로 google/fuzzing 저장소는 2025년 12월 27일에 보관(archive) 처리되어 읽기 전용입니다.

## 퍼저 선택 기준

읽은 내용을 바탕으로 정한 제 기준입니다.

- 소스가 있고 라이브러리 함수를 겨냥한다면 `LLVMFuzzerTestOneInput` 형태의 타깃을 작성합니다. libFuzzer로 바로 돌려 볼 수 있습니다.
- 소스가 있는 프로그램 전체를 퍼징하거나 계측과 변이 옵션을 다양하게 써 보려면 AFL++를 고릅니다.
- 소스가 없는 Linux 바이너리는 AFL++의 QEMU 모드나 Frida 모드부터 살펴봅니다.
- 소스가 없는 Windows나 macOS 바이너리에서 특정 함수를 겨냥한다면 Jackalope를 먼저 검토합니다.

세 도구 모두 입력을 만들고, 커버리지를 보고, 쓸 만한 입력을 다시 변이시키는 루프는 같습니다. 차이는 계측을 어디에서 얻는지와 타깃을 어떤 단위로 잡는지에 있었습니다 :)

## 참고 자료

- [AFLplusplus/AFLplusplus](https://github.com/AFLplusplus/AFLplusplus)
- [AFL++ Fuzzing in Depth](https://aflplus.plus/docs/fuzzing_in_depth/)
- [AFL++ Fuzzing Binary Only Targets](https://aflplus.plus/docs/fuzzing_binary-only_targets/)
- [AFL++ Features](https://aflplus.plus/features/)
- [LLVM libFuzzer 문서](https://llvm.org/docs/LibFuzzer.html)
- [googleprojectzero/Jackalope](https://github.com/googleprojectzero/Jackalope)
- [google/fuzzing](https://github.com/google/fuzzing/tree/master)
