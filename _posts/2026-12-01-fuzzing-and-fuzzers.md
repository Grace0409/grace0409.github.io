---
title: "퍼징의 종류와 AFL++, libFuzzer, Jackalope 비교"
description: 퍼징의 뜻과 종류를 쉬운 말로 정리하고 여러 퍼저의 차이를 비교한 뒤, libFuzzer와 AFL++로 심어 둔 메모리 버그를 찾아봤습니다.
date: 2026-12-01 16:00:00 +0900
category: tech-docs
tags: [fuzzing, aflplusplus, libfuzzer, jackalope]
---

프로그램의 버그를 사람이 하나씩 찾으려면 시간이 오래 걸립니다. 이상한 입력을 자동으로 계속 넣어 보면서 프로그램이 죽는 순간을 잡아내는 방법이 퍼징이고, 그 일을 해 주는 도구를 퍼저(fuzzer)라고 부릅니다.

이 글에서는 퍼징의 뜻과 종류를 정리하고 퍼저 여러 개의 차이를 비교합니다. AFL++, libFuzzer, Jackalope 세 개를 자세히 보고, 뒷부분에는 같은 예제를 libFuzzer와 AFL++로 직접 돌린 기록을 담았습니다.

## 먼저 알아 둘 용어

| 용어 | 쉬운 뜻 |
|---|---|
| 타깃 | 퍼징해서 시험하는 프로그램이나 함수 |
| 크래시 | 프로그램이 오류를 내고 비정상 종료하는 일 |
| 프로세스 | 실행 중인 프로그램 하나 |
| 시드 | 퍼저에 처음 넣어 주는 정상 입력 예시 |
| 코퍼스 | 퍼저가 모아 두고 다시 활용하는 입력 모음 |
| 변이 | 기존 입력의 일부를 바꾸거나 넣고 빼서 새 입력을 만드는 일 |
| 커버리지 | 입력을 넣었을 때 코드의 어느 부분까지 실행됐는지 나타낸 정보 |
| 계측 | 커버리지를 알 수 있도록 프로그램에 기록용 코드를 끼워 넣는 일 |
| 바이너리 | 컴파일이 끝난 실행 파일. 여기서는 소스 코드가 없는 상황을 말할 때 씁니다 |
| 새니타이저(sanitizer) | 메모리 오류처럼 숨은 오류를 실행 중에 잡아 주는 검사 기능 |
| 힙 오버플로 | 실행 중 할당받은 메모리의 범위를 넘어 읽거나 쓰는 버그 |

## 퍼징의 뜻

퍼징(fuzzing)은 프로그램에 비정상적이거나 예상 밖인 입력을 대량으로 넣어서 크래시, 멈춤, 메모리 오류 같은 이상 동작을 찾는 테스트 기법입니다. 사람이 입력을 하나씩 만드는 대신 퍼저가 입력을 계속 만들어 넣고, 문제를 일으킨 입력을 저장해 줍니다.

예를 들어 이미지 뷰어를 퍼징한다면 정상 이미지 몇 장을 조금씩 망가뜨린 파일을 수없이 열어 봅니다. 그중 뷰어가 죽는 파일이 나오면 파일을 처리하는 코드 어딘가에 버그가 있다는 단서가 됩니다.

특히 C/C++로 작성한 파일 해석 코드(파서)에 잘 맞습니다. 이런 코드에서는 메모리 버그가 자주 나옵니다. AddressSanitizer(ASan)라는 새니타이저를 함께 켜면 겉으로는 멀쩡히 지나갔을 메모리 오류도 크래시로 드러납니다.

## 퍼징의 기본 순서

커버리지를 활용하는 퍼저는 대체로 아래 순서를 반복합니다.

```text
1. 코퍼스에서 입력을 하나 고른다
2. 입력을 변이시킨다
3. 타깃을 실행하고 실행된 코드를 기록한다
4. 처음 보는 코드가 실행됐으면 그 입력을 코퍼스에 추가한다
5. 크래시가 났으면 입력을 따로 저장한다
6. 1번으로 돌아간다
```

핵심은 4번입니다. 조금 더 깊은 곳까지 들어간 입력을 저장해 두고 거기서 다시 변이하기 때문에, 시간이 지날수록 프로그램 안쪽의 코드에 닿게 됩니다.

## 퍼징의 종류

퍼징은 한 가지 기준으로만 나누지 않습니다. 자주 쓰는 기준 네 가지를 정리했습니다.

### 내부 정보를 아는 정도

| 종류 | 보는 정보 | 특징 |
|---|---|---|
| 블랙박스 | 응답이나 크래시 같은 바깥 반응 | 준비가 쉽지만 어느 코드까지 실행됐는지 알 수 없음 |
| 그레이박스 | 바깥 반응과 커버리지 같은 가벼운 실행 정보 | 속도와 정확도의 균형이 좋아 많이 쓰임 |
| 화이트박스 | 코드의 조건문 내용까지 분석 | 원하는 경로를 정확히 노릴 수 있지만 분석이 느림 |

화이트박스 방식에는 심볼릭 실행이 쓰입니다. 입력을 실제 값 대신 미지수로 두고, 특정 조건문을 통과하려면 어떤 값이어야 하는지 계산하는 기법입니다.

도구 설명에 나오는 블랙박스 바이너리는 대개 소스 코드가 없다는 뜻입니다. 소스가 없어도 실행 파일을 계측해 커버리지를 받으면 방식은 그레이박스에 해당합니다.

### 입력을 만드는 방법

- 변이 기반: 기존 입력을 조금씩 바꿔 새 입력을 만듭니다. 입력 형식을 몰라도 시작할 수 있습니다.
- 생성 기반: 입력 형식의 규칙(문법, 명세)을 바탕으로 입력을 처음부터 만듭니다. 통신 규약처럼 형식이 까다로운 대상에 유리합니다.

### 커버리지 활용 여부

커버리지 기반 퍼징은 처음 보는 코드를 실행시킨 입력을 남겨 변이를 이어 갑니다. 커버리지를 보지 않는 퍼저는 어떤 입력이 쓸모 있었는지 모른 채 계속 새 입력을 넣습니다. AFL이 커버리지 기반의 대표적인 예이고, 아래의 AFL++, libFuzzer, Jackalope도 모두 이 방식입니다.

### 퍼징하는 대상

| 대상 | 입력의 형태 | 도구 예시 |
|---|---|---|
| 파일 해석 코드, 라이브러리 | 파일이나 바이트 배열 | AFL++, libFuzzer, honggfuzz |
| 소스 없는 프로그램 | 파일이나 함수 인자 | Jackalope, AFL++의 바이너리 모드 |
| 네트워크 프로토콜 | 통신 메시지 | boofuzz |
| 운영체제 커널 | 시스템 콜(프로그램이 커널에 보내는 요청) | syzkaller |
| 웹 서비스 | URL, 헤더, 요청 본문 | ffuf |

### 구조 인식 퍼징

PNG 이미지나 압축 파일은 앞부분의 정해진 값과 검사용 합계(체크섬)가 맞아야 읽힙니다. 바이트를 아무렇게나 바꾸면 대부분 첫 검사에서 거절되고 안쪽 코드는 실행되지 않습니다.

구조 인식 퍼징은 입력을 먼저 해석해서 의미 있는 단위로 바꾼 다음 다시 원래 형식으로 조립합니다. google/fuzzing 저장소의 structure-aware fuzzing 문서가 직접 만든 변이 코드(커스텀 변이기)로 이렇게 하는 방법을 보여 줍니다. Google의 데이터 정의 형식인 protobuf로 입력 구조를 적어 두는 libprotobuf-mutator도 같은 계열입니다. 다만 입력 형식마다 손으로 해야 하는 작업이 꽤 많다고 문서에 적혀 있습니다.

## AFL++

[AFL++](https://github.com/AFLplusplus/AFLplusplus)는 Michal Zalewski가 처음 만든 AFL(american fuzzy lop)의 코드를 이어받아 커뮤니티가 개발하는 퍼저입니다. README는 Google의 AFL보다 빠르고 변이와 계측 방식이 다양하다고 소개합니다.

가장 눈에 띄는 점은 계측 방법을 상황에 맞춰 고를 수 있다는 것입니다.

| 상황 | 쓰는 방식 |
|---|---|
| 소스가 있을 때 | LLVM이나 GCC로 컴파일하면서 계측 |
| 소스 없는 Linux 프로그램 | QEMU 모드(가상 실행기로 돌리며 계측) |
| 소스 없는 macOS 프로그램 | Frida 모드(실행 중인 프로그램에 코드를 끼워 넣는 도구 활용) |
| 소스 없는 Windows 실행 파일 | QEMU 모드와 Wine(Linux에서 Windows 프로그램을 돌리는 도구) |
| Linux가 아닌 환경의 코드 | Unicorn 모드(CPU만 흉내 내는 에뮬레이터 활용) |

문서에 따르면 QEMU와 Frida 모드는 컴파일할 때 계측하는 방식보다 대략 2~5배 느립니다.

그 밖에 알아 두면 좋은 기능은 다음과 같습니다.

- 퍼시스턴트 모드: 입력마다 프로그램을 새로 켜지 않고, 켜 둔 상태에서 입력만 바꿔 반복 실행합니다. 속도 차이가 커서 문서에서도 가능하면 쓰라고 권합니다.
- CmpLog: 프로그램이 입력을 어떤 값과 비교하는지 기록해 변이에 활용합니다. `x == 0xdeadbeef`처럼 우연히 맞히기 어려운 조건을 통과하는 데 도움이 됩니다.
- 파워 스케줄: 어떤 입력에 변이 기회를 더 줄지 정하는 규칙을 고를 수 있습니다.
- 커스텀 변이기: 직접 만든 변이 코드를 붙일 수 있고, 문법을 기반으로 하는 변이기 예제도 저장소에 들어 있습니다.

소스가 있을 때의 기본 사용법은 두 단계입니다. 계측용 컴파일러로 빌드하고, `afl-fuzz`에 시드 폴더(`-i`)와 결과 폴더(`-o`)를 알려 줍니다.

```bash
afl-clang-fast -o target target.c
afl-fuzz -i seeds -o findings -- ./target @@
```

타깃이 파일을 읽는 프로그램이라면 `@@` 자리에 AFL++가 만든 입력 파일 이름이 들어갑니다. 키보드 입력(표준 입력)을 읽는 프로그램은 `@@`를 빼면 됩니다. 크래시와 멈춤을 일으킨 입력은 결과 폴더 아래 `crashes/`, `hangs/`에 쌓입니다.

여러 개를 동시에 돌릴 때는 같은 새니타이저를 켠 인스턴스를 하나만 두라고 문서에서 권합니다. 새니타이저는 CPU와 메모리를 많이 쓰는데, 다른 인스턴스가 찾은 입력이 공유되므로 하나로도 검사가 되기 때문입니다.

## libFuzzer

libFuzzer는 컴파일러 프로젝트인 LLVM에 포함된 커버리지 기반 퍼징 엔진입니다. 프로그램을 통째로 실행하지 않고, 퍼징용 함수 하나를 정해 두면 같은 프로세스 안에서 입력만 바꿔 계속 호출합니다. 함수의 형태는 정해져 있습니다.

```cpp
extern "C" int LLVMFuzzerTestOneInput(const uint8_t *Data, size_t Size) {
  DoSomethingWithData(Data, Size);
  return 0;
}
```

`Data`는 퍼저가 만든 입력이고 `Size`는 그 길이입니다. 시험하고 싶은 코드에 이 두 값을 넘기면 됩니다.

빌드할 때 `-fsanitize=fuzzer`를 주면 계측과 퍼징 엔진 연결이 함께 이루어집니다. 보통 `-fsanitize=address`(ASan)와 `-g`(디버깅 정보)를 같이 씁니다. 타깃을 다시 컴파일해야 하므로 소스가 필요합니다. 위 함수 형태는 AFL 같은 다른 퍼저에서도 사용할 수 있어서, 한 번 만들어 두면 활용 범위가 넓습니다.

알아 둘 점도 있습니다. LLVM 문서에 따르면 원래 개발자들은 libFuzzer 개발을 멈추고 Centipede라는 다른 퍼징 엔진으로 옮겨 갔습니다. 중요한 버그는 계속 고치지만 큰 새 기능은 기대하지 말라고 안내합니다.

## Jackalope

[Jackalope](https://github.com/googleprojectzero/Jackalope)는 Google의 보안 연구팀 Project Zero의 저장소에 공개된 퍼저로, 소스가 없는 실행 파일을 대상으로 합니다. Windows, macOS, Linux, Android를 지원합니다. README는 커버리지 기반 퍼저 상당수가 소스 코드를 요구하고, 실행 파일만으로 되는 도구는 특히 Windows와 macOS에서 드물며 고쳐 쓰기도 쉽지 않다는 점을 만든 이유로 듭니다.

- 계측은 기본적으로 TinyInst라는 도구가 맡습니다. Linux에는 소스가 있을 때 컴파일러 계측(Sanitizer Coverage)을 쓰는 방식도 있습니다.
- 일반적인 바이너리 변이기와 문법 기반 변이 기능이 들어 있습니다. 고급 변이 전략은 아직 포함하지 않는다고 README에 적혀 있습니다.
- 변이 방식, 입력 전달 방식, 계측 방식을 사용자가 코드로 바꿔 끼울 수 있게 설계됐습니다.
- 한 컴퓨터에서는 여러 스레드로 동시에 실행합니다. 여러 컴퓨터라면 서버 하나가 입력, 크래시, 커버리지를 모아 나눠 줍니다.

README에 실린 Windows 예시 명령은 다음과 같습니다.

```text
fuzzer.exe -in in -out out -t 1000 -delivery shmem -instrument_module test.exe
  -target_module test.exe -target_method fuzz -nargs 1 -iterations 10000
  -persist -loop -cmp_coverage -- test.exe -m @@
```

| 옵션 | 뜻 |
|---|---|
| `-in`, `-out` | 시드 폴더와 결과 폴더 |
| `-t 1000` | 입력 하나의 제한 시간(밀리초) |
| `-delivery shmem` | 입력을 파일 대신 공유 메모리로 전달 |
| `-instrument_module` | 커버리지를 수집할 모듈 |
| `-target_module`, `-target_method` | 반복 호출할 함수의 위치와 이름 |
| `-nargs 1` | 그 함수의 인자 개수 |
| `-persist -loop`, `-iterations 10000` | 프로그램을 끄지 않고 함수를 최대 10000번 반복 |
| `-cmp_coverage` | 여러 바이트를 비교하는 조건을 풀도록 돕는 기능 |

대상 모듈과 함수를 직접 지정하기 때문에, 소스가 없어도 원하는 함수만 골라 퍼징할 수 있습니다.

## 세 퍼저 비교

| 항목 | AFL++ | libFuzzer | Jackalope |
|---|---|---|---|
| 실행 단위 | 프로그램 전체 또는 반복 구간 | 퍼징용 함수 | 프로그램 전체 또는 지정한 함수 |
| 소스 코드 | 없어도 가능 | 필요 | 없어도 가능 |
| 계측 | 컴파일러, QEMU, Frida, Unicorn 등 | Clang 컴파일러 | TinyInst, Linux는 컴파일러 계측도 가능 |
| 주요 환경 | Linux 중심, macOS 지원 | libFuzzer가 포함된 Clang | Windows, macOS, Linux, Android |
| 확장 | 커스텀 변이기 | 커스텀 변이기, libprotobuf-mutator | 구성 요소를 코드로 교체, 문법 변이 |
| 병렬 실행 | 여러 개를 띄워 입력 공유 | `-jobs`, `-workers` 옵션 | 여러 스레드, 서버 연결 |

차이를 한 줄씩 줄이면 이렇습니다. AFL++는 선택지가 가장 다양한 범용 도구입니다. libFuzzer는 함수 하나를 빠르게 시험하기 좋습니다. Jackalope는 소스 없는 Windows, macOS 프로그램을 다루는 데 초점이 있습니다.

환경 항목은 제가 읽은 문서 범위에서 정리했으므로, 실제로 설치할 때는 각 저장소의 최신 문서를 확인하는 편이 안전합니다.

## 그 밖의 퍼저

대상이 다르면 도구도 달라집니다. 직접 실행해 보지는 않았고 각 저장소의 소개를 기준으로 정리했습니다.

| 퍼저 | 대상 | 특징 |
|---|---|---|
| [honggfuzz](https://github.com/google/honggfuzz) | 일반 프로그램, 라이브러리 | 커버리지 기반. 컴파일러 계측 외에 Intel CPU의 추적 기능(BTS, PT)도 활용 |
| [syzkaller](https://github.com/google/syzkaller) | 운영체제 커널 | 커버리지를 보며 시스템 콜을 조합해 시험. Linux, FreeBSD, Windows 등 지원 |
| [boofuzz](https://github.com/jtpereyda/boofuzz) | 네트워크 프로토콜 | Sulley의 후속 프로젝트. Python으로 메시지 구조를 정의 |
| [ffuf](https://github.com/ffuf/ffuf) | 웹 서비스 | 단어 목록의 값을 요청의 `FUZZ` 자리에 넣어 숨은 경로나 파라미터를 탐색 |

웹 취약점 제보(버그바운티)에서 자주 말하는 퍼징은 ffuf 같은 방식에 가깝습니다. 사용법은 다음처럼 간단합니다. 주소는 예시용이고, 실제로는 허가받은 대상과 정해진 요청 속도 안에서만 실행해야 합니다.

```bash
ffuf -w wordlist.txt -u https://example.com/FUZZ
```

## 좋은 퍼징 함수의 조건

도구만큼 시험할 함수(퍼징 타깃)를 어떻게 만드는지도 중요합니다. google/fuzzing의 good fuzz target 문서에서 눈에 띈 항목을 추렸습니다.

- 빈 입력, 큰 입력, 깨진 입력을 모두 받아도 정상적으로 끝나야 합니다. 입력에 따라 `exit()`나 `abort()`를 불러 프로그램을 끝내면 안 됩니다.
- 같은 입력에는 같은 동작을 해야 합니다. 입력과 상관없는 난수는 퍼징 효율을 떨어뜨립니다.
- 빨라야 합니다. 문서는 좋은 타깃이 보통 CPU 코어당 초당 1000회 이상 실행되고, 초당 10회 미만이면 문제를 의심하라고 설명합니다.
- 범위가 좁아야 합니다. 여러 파일 형식을 처리하는 코드는 형식마다 타깃을 나눕니다.
- 작은 시드 모음을 함께 관리합니다. 버그를 일으켰던 입력도 넣어 두면, 고친 버그가 다시 생기는지 확인할 수 있습니다.
- 화면 출력이나 디스크 읽기, 쓰기는 줄입니다.

## libFuzzer 실습

### 예제 코드

libFuzzer 튜토리얼의 `fuzz_me.cc`와 같은 구조로 예제를 만들었습니다. 입력이 `FUZ`로 시작하면 네 번째 바이트인 `data[3]`까지 읽습니다. 길이가 정확히 3이면 없는 위치를 읽게 되는 버그입니다.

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

### 실행 결과

환경은 WSL(Windows에서 Linux를 돌리는 기능)의 Ubuntu 24.04와 clang 18.1.3입니다. 시드 없이 시작했고, 결과를 다시 확인할 수 있게 난수 시드 값을 고정했습니다. 여기서 `-seed`는 무작위 선택의 시작값이며 앞에서 말한 시드 입력과는 다릅니다. 아래 빌드 명령에는 최적화 옵션(`-O1`, `-O2` 등)이 없는데, 그 이유는 AFL++ 실습에서 설명합니다.

```bash
clang++ -g -fsanitize=address,fuzzer fuzz_me.cc -o fuzz_me
./fuzz_me -seed=1 -print_final_stats=1
```

흐름이 보이는 줄만 남기면 다음과 같습니다. 중간은 `...`로 줄였고 파일 경로는 짧게 바꿨습니다.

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

| 표시 | 뜻 |
|---|---|
| `#12439` | 그때까지의 실행 횟수 |
| `NEW`, `REDUCE` | 새 코드를 찾음, 같은 효과를 내는 더 작은 입력을 찾음 |
| `cov` | 지금까지 실행해 본 코드 지점의 수 |
| `corp` | 코퍼스의 입력 개수와 전체 크기 |
| `L` | 해당 입력의 길이 |
| `MS` | 이 입력을 만들 때 쓴 변이 방법 |

`cov`가 3에서 7까지 한 칸씩 늘어난 부분은 길이 검사와 `F`, `U`, `Z` 비교를 차례로 통과한 결과로 읽힙니다. `#12439` 줄의 `CMP`는 타깃이 비교하던 값을 libFuzzer가 가져와 변이에 썼다는 표시입니다.

흥미로운 지점은 142090번째 실행입니다. 이때 `cov`는 이미 7이 됐지만 입력 길이가 118바이트라서 `data[3]`은 범위 안이었고, 크래시가 나지 않았습니다. 이후 libFuzzer가 같은 커버리지를 유지하는 더 짧은 입력을 찾아 나갔고, 길이가 3이 되는 순간 ASan이 오류를 잡았습니다. 저장된 크래시 입력은 딱 `FUZ`였습니다!

시드 값을 1부터 5까지 바꿔 가며 크래시까지의 실행 횟수도 확인했습니다. 값마다 두 번씩 돌렸고 횟수가 같게 나왔습니다.

| 시드 값 | 크래시까지 실행 횟수 | 크래시 입력 |
|---|---|---|
| 1 | 143,459 | `FUZ` |
| 2 | 12,678 | `FUZ` |
| 3 | 29,102 | `FUZ` |
| 4 | 38,560 | `FUZ` |
| 5 | 21,601 | `FUZ` |

길이를 3으로 정해 놓고 세 바이트를 완전히 무작위로 뽑으면 맞을 확률은 약 1,677만분의 1(256의 세제곱분의 1)입니다. 이번에는 가장 오래 걸린 경우도 15만 번 안에 찾았습니다. 한 글자를 맞힐 때마다 그 입력을 저장해 두는 커버리지 활용의 효과입니다. 다만 아주 작은 예제라서 실제 라이브러리에서의 성능을 짐작하는 근거로 삼기는 어렵습니다.

### 크래시 재현과 수정 확인

크래시를 찾은 다음에는 같은 오류가 다시 나는지 확인합니다. 저장된 파일을 실행 인자로 주면 그 입력 하나만 실행합니다.

```bash
./fuzz_me crash-0eb8e4ed029b774d80f2b66408203801cb982a60
```

같은 6번째 줄에서 `heap-buffer-overflow`가 다시 나왔습니다. 원인은 길이 검사였으므로 `size >= 3`을 `size >= 4`로 고쳤습니다.

```cpp
  return size >= 4 && data[0] == 'F' && data[1] == 'U' &&
         data[2] == 'Z' && data[3] == 'Z';
```

고친 코드를 `fuzz_me_fixed.cc`로 저장해 다시 빌드하고, 두 가지를 확인했습니다.

```bash
clang++ -g -fsanitize=address,fuzzer fuzz_me_fixed.cc -o fixed
./fixed crash-0eb8e4ed029b774d80f2b66408203801cb982a60
./fixed -seed=1 -runs=10000000 -print_final_stats=1
```

크래시 입력은 오류 없이 실행됐습니다. 이어서 빈 코퍼스에서 다시 1,000만 번을 돌렸는데 10초가 걸렸고 새 크래시는 나오지 않았습니다. 퍼징에서 크래시가 없다는 결과는 버그가 없다는 증명이 아니라, 이 조건에서 찾지 못했다는 뜻으로 받아들여야 합니다.

## AFL++ 실습

### 같은 함수로 빌드

libFuzzer에서 쓴 `fuzz_me.cc`를 고치지 않고 AFL++로도 돌렸습니다. AFL++ 컴파일러에 `-fsanitize=fuzzer`를 주면 `LLVMFuzzerTestOneInput` 함수를 대신 호출해 주는 연결 코드(드라이버)가 붙습니다. 입력은 드라이버가 함수에 바로 넘기므로 `@@`는 필요 없습니다.

환경은 WSL의 Ubuntu 24.04이고, Ubuntu 저장소의 AFL++ 4.09c와 clang 17을 썼습니다. README에 적힌 릴리스(5.03c)보다 오래된 버전입니다. 관리자 권한 없이 패키지를 홈 폴더에 풀어 실행했고, ASan 실행 라이브러리가 든 `libclang-rt-17-dev` 패키지도 함께 받았습니다.

비교를 위해 기본 설정 빌드와 최적화를 끈 빌드를 하나씩 만들었습니다. 최적화는 컴파일러가 실행 파일을 더 빠르게 만들려고 코드를 정리하는 일입니다.

```bash
export AFL_USE_ASAN=1
afl-clang-fast++ -g -fsanitize=fuzzer fuzz_me.cc -o fuzz_o3
AFL_DONT_OPTIMIZE=1 afl-clang-fast++ -g -fsanitize=fuzzer fuzz_me.cc -o fuzz_o0

mkdir seeds
printf 'a' > seeds/seed

export AFL_SKIP_CPUFREQ=1
export AFL_I_DONT_CARE_ABOUT_MISSING_CRASHES=1
export AFL_BENCH_UNTIL_CRASH=1
afl-fuzz -i seeds -o out_o3 -s 1 -V 60 -- ./fuzz_o3
```

AFL++는 시작할 때 시드 파일이 필요해서 `a` 한 글자를 넣었습니다. `-s`는 난수 시작값, `-V`는 최대 실행 시간(초)입니다. `AFL_BENCH_UNTIL_CRASH`는 첫 크래시에서 멈추게 합니다. `AFL_I_DONT_CARE_ABOUT_MISSING_CRASHES`는 WSL처럼 크래시 정보를 다른 프로그램으로 넘기는 환경에서 AFL++의 시작 전 점검을 건너뛰는 설정입니다. 크래시를 놓칠 수 있으므로 실제 점검에서는 AFL++의 안내에 따라 시스템 설정을 맞추는 편이 좋습니다.

### 크래시가 나오지 않은 이유

기본 설정 빌드는 60초 동안 7,397,263번 실행했는데 크래시가 하나도 없었습니다. 코퍼스는 처음의 1개에서 늘지 않았습니다. `FUZ`가 담긴 파일을 직접 넣어도 `Execution successful`이 출력됐습니다.

원인은 최적화였습니다. AFL++ 컴파일러는 따로 끄지 않으면 `-O3`를 적용합니다. 예제의 `LLVMFuzzerTestOneInput`은 `FuzzMe`의 반환값을 쓰지 않으므로, 컴파일러가 필요 없는 계산으로 보고 지운 것으로 판단했습니다. `nm` 명령으로 확인하니 최적화를 끈 실행 파일에만 `FuzzMe`가 남아 있었습니다. 읽는 코드가 사라지면 ASan이 잡을 오류도 없습니다.

libFuzzer에서도 같은 일이 생기는지 확인했습니다.

| 빌드 | 확인 방법 | 결과 |
|---|---|---|
| AFL++ 기본 설정(`-O3`) | 60초 퍼징 | 크래시 없음 |
| AFL++ 최적화 끔 | 퍼징 | 크래시 발견 |
| libFuzzer `-O1` | `FUZ` 파일 실행 | 정상 종료 |
| libFuzzer `-O2` | 2,000,000번 퍼징 | 크래시 없음 |
| libFuzzer 최적화 옵션 없음 | 퍼징 | 크래시 발견 |

도구의 차이가 아니라 빌드 옵션의 차이였습니다. LLVM 문서의 예시 빌드 명령에는 `-O1`이 들어 있어서, 이런 작은 예제를 그대로 따라 하면 버그를 못 볼 수 있습니다.

### 최적화를 끈 결과

```bash
afl-fuzz -i seeds -o out_o0 -s 1 -V 90 -- ./fuzz_o0
```

난수 시작값 1부터 5까지 모두 1초 안에 크래시가 나왔고, 크래시 입력은 `FUZ`였습니다. 값마다 두 번씩 돌렸을 때 실행 횟수도 같았습니다. 앞에서 구한 libFuzzer 결과와 나란히 놓으면 다음과 같습니다.

| 시드 값 | libFuzzer | AFL++ |
|---|---|---|
| 1 | 143,459 | 46,467 |
| 2 | 12,678 | 17,376 |
| 3 | 29,102 | 31,500 |
| 4 | 38,560 | 19,067 |
| 5 | 21,601 | 8,623 |

숫자는 크래시를 찾기까지의 실행 횟수입니다. 컴파일러 버전, 시작 입력, 난수를 쓰는 방식이 서로 다르고 예제도 아주 작아서, 어느 도구가 빠른지 판단하는 근거로 쓸 수는 없습니다.

크래시 파일은 `out_o0/default/crashes/`에 저장됩니다. 시드 값 1의 파일 이름은 다음과 같았습니다.

```text
id:000000,sig:06,src:000004,time:630,execs:46467,op:havoc,rep:1
```

`time`은 발견까지 걸린 시간(밀리초), `execs`는 실행 횟수, `op:havoc`은 여러 변이를 무작위로 섞는 단계에서 나왔다는 뜻입니다. 이 파일을 실행 인자로 넣어 재현했습니다.

```bash
./fuzz_o0 out_o0/default/crashes/id:000000*
```

```text
==2081==ERROR: AddressSanitizer: use-after-poison on address 0x738de5771803 ...
READ of size 1 at 0x738de5771803 thread T0
```

libFuzzer에서는 `heap-buffer-overflow`였는데 여기서는 `use-after-poison`으로 나옵니다. AFL++ 드라이버는 입력을 더 큰 버퍼에 담고, 남는 영역을 ASan에 접근 금지 구역으로 표시합니다. 입력 바로 뒤를 읽는 같은 버그가 다른 이름으로 보고된 것입니다.

이번 실습에서 얻은 점검 순서가 있습니다. 크래시가 나오지 않으면 퍼저를 바꾸기 전에 시험하려던 코드가 실행 파일에 남아 있는지, 코퍼스가 늘고 있는지부터 확인합니다.

## 대규모 운영 도구

google/fuzzing 저장소는 관련 프로젝트도 소개합니다. ClusterFuzz는 많은 컴퓨터에서 퍼징을 돌리는 기반 시스템이고, OSS-Fuzz는 오픈소스 프로젝트를 계속 퍼징해 주는 서비스입니다. FuzzBench는 퍼저의 성능을 비교하는 서비스입니다. 이 셋은 이번에 직접 써 보지는 않았습니다. 참고로 google/fuzzing 저장소는 2025년 12월 27일에 보관 처리되어 읽기만 가능합니다.

## 퍼저 선택 기준

읽고 실습한 내용을 바탕으로 정한 제 기준입니다.

| 상황 | 먼저 볼 도구 |
|---|---|
| 소스가 있고 함수 하나를 시험할 때 | libFuzzer |
| 소스가 있는 프로그램 전체를 퍼징할 때 | AFL++ |
| 소스 없는 Linux 프로그램 | AFL++의 QEMU, Frida 모드 |
| 소스 없는 Windows, macOS 프로그램의 특정 함수 | Jackalope |
| 커널, 통신 규약, 웹 | syzkaller, boofuzz, ffuf |

도구가 달라도 입력을 만들고, 반응을 보고, 문제를 일으킨 입력을 남기는 흐름은 비슷합니다. 대상이 무엇인지, 소스가 있는지, 실행 정보를 어떻게 얻는지를 먼저 확인하면 선택이 훨씬 쉬워집니다 :)

## 참고 자료

- [AFLplusplus/AFLplusplus](https://github.com/AFLplusplus/AFLplusplus)
- [AFL++ Fuzzing in Depth](https://aflplus.plus/docs/fuzzing_in_depth/)
- [AFL++ Fuzzing Binary Only Targets](https://aflplus.plus/docs/fuzzing_binary-only_targets/)
- [AFL++ Features](https://aflplus.plus/features/)
- [LLVM libFuzzer 문서](https://llvm.org/docs/LibFuzzer.html)
- [googleprojectzero/Jackalope](https://github.com/googleprojectzero/Jackalope)
- [google/fuzzing](https://github.com/google/fuzzing/tree/master)
