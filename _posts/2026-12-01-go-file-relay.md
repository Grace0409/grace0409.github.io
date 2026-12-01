---
title: "Golang으로 파일 공유 서비스 만들기 — File Relay와 파일 업로드 보안"
description: Go 표준 라이브러리 기반 파일 공유 서비스의 구현, 보안 검증 설계 및 Render 무료 배포 기록입니다.
date: 2026-12-01 18:00:00 +0900
category: dev
tags: [golang, backend, file-upload, web-security, render]
---

파일을 업로드하면 다른 사람에게 전달할 수 있는 링크가 생성되는 서비스를 Go로 구성했습니다. 이번 개발 미션의 목표는 HTTP 서버, multipart/form-data, 파일 저장 및 공유 링크의 동작 구조를 이해하고 파일 업로드에서 어떤 보안 검증이 필요한지 살펴보는 것입니다.

- 실제 서비스: [File Relay](https://grace0409-file-relay.onrender.com/)
- 전체 코드: [GitHub 프로젝트 폴더](https://github.com/Grace0409/grace0409.github.io/tree/main/go-file-share)
- 최초 배포: 2026년 12월 1일, Render Free (Singapore)
- 외부 브라우저 접속 및 웹 UI 업로드·다운로드 확인. Windows PowerShell에서 curl.exe를 이용한 외부 서버 업로드·다운로드와 SHA-256 해시 비교도 완료했습니다.

![실제 배포된 File Relay 웹 UI](/assets/img/go-file-relay/site.png)

*그림 1. 외부 브라우저에서 확인한 실제 서비스 화면. 사용자 제공 캡처를 잘라내고 용량을 줄였습니다. 아래 실행 증빙도 실제 화면을 사용하며, 공유 ID 등은 가렸습니다.*

## 1. 프로젝트 구조

### 1.1 설계 목표와 기술 선택

처음부터 회원가입, 복잡한 프론트엔드 프레임워크, 별도 DB 서버를 도입하면 파일 업로드 자체의 동작을 파악하기 어려워집니다. 그래서 이번 프로젝트에서는 Go 표준 라이브러리만으로 HTTP 요청을 처리하고, HTML과 JavaScript로 화면을 구성하는 방식을 선택했습니다.

| 구성 요소 | 사용 기술 | 선택 이유 |
|---|---|---|
| HTTP 서버 | net/http | 요청과 응답 및 라우팅을 직접 다룰 수 있음 |
| 파일 전송 | mime/multipart, io | multipart 요청을 읽고 데이터 크기를 제한 |
| 공유 식별자 | crypto/rand, encoding/hex | 예측하기 어려운 식별자를 URL에 사용 |
| 메타데이터 | encoding/json | 추가 데이터베이스 없이 파일명, 크기, 만료 시각 저장 |
| 동시성 | sync.Mutex, channel | 저장소 갱신 경쟁과 동시 업로드 제한 |
| 배포 | Docker, Render Free | GitHub 소스에서 실행 파일을 빌드하고 외부에 공개 |

### 1.2 프로젝트 파일 구성

```text
go-file-share/
├── main.go          # 라우팅, 인증, 검증, 저장, 다운로드
├── main_test.go     # HTTP 핸들러 단위 및 통합 테스트
├── index.html      # 화면, fetch 요청, 공유 링크 표시
├── go.mod          # Go 모듈 정의
├── Dockerfile      # 빌드 및 실행 환경
├── .dockerignore
├── .gitignore
└── README.md
```

실행 시 생성되는 data 디렉터리는 Git에 올리지 않습니다. 소스코드와 실제 업로드 데이터는 분리하고, 비밀값도 환경 변수로 관리합니다.

### 1.3 요청 처리 구조

```text
Browser / curl -> Go net/http -> upload/download handler
                                 -> file storage + JSON metadata
```

Go의 표준 라이브러리만 사용했습니다. 브라우저와 curl은 동일한 API를 이용합니다. HTML은 embed 패키지로 실행 파일에 포함하고, 초기 설계의 SQLite는 별도의 DB 설치가 필요 없는 JSON 메타데이터로 변경했습니다.

| 경로 | 역할 |
|---|---|
| GET / | 업로드 화면 |
| POST /api/upload | 파일 업로드 및 공유 URL 반환 |
| GET /d/{id} | 파일 다운로드 |
| GET /health | 서버 상태 확인 |

### 1.4 Go 문법과 구현의 연결

| Go 개념 | File Relay에서 사용한 사례 |
|---|---|
| 구조체 | record에 원본 이름, 크기, 만료 시간을 보관 |
| 메서드와 리시버 | service.upload, service.download가 서버 상태를 공유 |
| 슬라이스 | 파일을 []byte 형태로 읽고 검증 |
| 에러 반환 | 파일 처리나 요청 파싱 실패를 즉시 HTTP 오류로 반환 |
| defer | 파일 핸들, 임시 디렉터리, 뮤텍스 잠금 해제 |
| goroutine | 주기적으로 만료된 파일을 정리 |
| channel | 최대 네 건의 동시 업로드를 제한 |

## 2. HTTP 서버와 파일 업로드

### 2.1 라우팅과 서버 초기화

```go
m := http.NewServeMux()
m.HandleFunc("POST /api/upload", s.upload)
m.HandleFunc("GET /d/{id}", s.download)
```

ServeMux는 HTTP 메서드와 경로를 기준으로 핸들러를 선택합니다. 업로드는 서버 상태를 변경하므로 POST, 다운로드는 저장된 데이터를 읽으므로 GET으로 설계했습니다. Go 1.22 이후의 ServeMux 경로 패턴을 사용해 공유 ID를 요청 경로에서 추출할 수 있습니다.

서버 시작 시에는 업로드 토큰의 최소 길이와 공개 URL의 형식을 검사합니다. 공개 URL은 서버 설정에서 읽으며, 요청의 Host 헤더를 그대로 사용하지 않습니다. 잘못된 설정이면 서버를 시작하지 않는 방식입니다.

### 2.2 multipart/form-data

Go의 net/http에서는 ServeMux로 HTTP 메서드와 URL에 따라 요청을 처리합니다. 브라우저의 FormData나 curl의 -F 옵션은 multipart/form-data 요청을 생성합니다. 서버는 MultipartReader를 이용해 파일을 읽고, MaxBytesReader와 LimitReader로 요청과 파일 크기를 제한합니다. 클라이언트의 검증은 우회할 수 있기 때문에 실제 허용 여부는 서버에서 판단합니다.

```go
r.Body = http.MaxBytesReader(w, r.Body, maxFile+(64<<10))
mr, e := r.MultipartReader()
// 오류 및 파트 검증 생략
part, e := mr.NextPart()
b, e := io.ReadAll(io.LimitReader(part, maxFile+1))
```

위 코드는 주요 로직을 발췌한 것입니다. 전체 오류 처리는 저장소의 main.go를 참고하면 됩니다.

multipart/form-data는 하나의 HTTP 본문에 여러 파트를 담는 형식입니다. 각 파트는 boundary로 분리되고 Content-Disposition에 필드명과 파일명이 포함됩니다. 파일 내용은 일반적인 JSON 문자열로 변환하지 않고 바이트로 전달됩니다.

```text
POST /api/upload
Authorization: Bearer [비공개 토큰]
Content-Type: multipart/form-data; boundary=...

--boundary
Content-Disposition: form-data; name="file"; filename="test.txt"
Content-Type: text/plain

File Relay Test
--boundary--
```

위는 요청 구조를 설명하기 위한 예시이며 실제 네트워크 캡처가 아닙니다. MultipartReader로 파트를 순서대로 읽고, file이라는 이름의 파일 파트 하나만 허용합니다. MaxBytesReader는 HTTP 본문 전체를, LimitReader는 실제 파일 내용을 제한합니다. 두 제한을 구분하는 이유는 multipart 헤더와 boundary 역시 HTTP 본문에 포함되기 때문입니다.

### 2.3 웹 UI와 API의 연결

```javascript
const f = new FormData();
f.append('file', fileInput.files[0]);
const response = await fetch('/api/upload', {
  method: 'POST',
  headers: { Authorization: 'Bearer ' + token },
  body: f
});
const result = await response.json();
```

실제 index.html의 흐름을 가독성 있게 정리한 예시입니다. FormData를 전달할 때 Content-Type을 직접 지정하지 않으면 브라우저가 boundary를 포함한 헤더를 생성합니다. curl의 -F 옵션도 동일한 multipart 요청을 만듭니다. 두 클라이언트가 하나의 API를 사용하므로 보안 검증을 각각 중복 구현할 필요가 없습니다.

## 3. 공유 링크와 저장 방식

```go
var random [16]byte
if _, e = rand.Read(random[:]); e != nil {
    fail(w, 500, "token generation failed")
    return
}
id := hex.EncodeToString(random[:])
```

16바이트의 암호학적 난수를 32자리 16진수 문자열로 변환해 공유 ID를 생성합니다. 원본 파일명은 메타데이터에만 보관하고, 저장 디렉터리는 ID로 구성합니다. 파일과 JSON 메타데이터는 임시 디렉터리에 기록한 뒤 이름을 변경합니다. 다운로드 시에는 ID 형식과 만료 시각을 확인합니다.

공유 링크를 아는 사람은 누구나 다운로드할 수 있으므로 링크 자체가 접근 권한을 의미합니다. 민감한 데이터의 공유는 피해야 합니다.

### 3.1 실제 저장 형태

```text
data/
└── [32자리 랜덤 ID]/
    ├── blob       # 실제 파일의 바이트
    └── meta.json  # 이름, 크기, 만료 시각
```

같은 파일명을 두 번 업로드해도 다른 ID를 발급합니다. 원본 이름은 다운로드 시 표시할 정보일 뿐 실제 저장 경로를 결정하지 않습니다. 임시 디렉터리에서 두 파일을 작성한 후 최종 이름으로 변경하여 완성되지 않은 업로드가 일반 다운로드 경로에 노출되는 것을 줄입니다. 충돌이 감지되면 기존 파일을 덮어쓰지 않고 오류를 반환합니다.

### 3.2 다운로드와 만료

```go
id := r.PathValue("id")
if !idPattern.MatchString(id) {
    http.NotFound(w, r)
    return
}
```

다운로드 핸들러는 먼저 ID가 32자리 소문자 16진수인지 검사합니다. 메타데이터가 없거나 만료된 경우에도 404를 반환합니다. 유효한 경우 파일을 열고 Content-Disposition으로 다운로드 이름을 지정합니다. 별도의 goroutine은 1분마다 저장소를 검사하여 만료 파일을 정리합니다.

24시간 만료는 애플리케이션 정책이며 무료 호스팅 환경의 영구 보관을 보장하지 않습니다. 또한 이미 시작된 다운로드를 만료 시점에 강제 중단하는 기능은 구현하지 않았습니다.

## 4. 파일 업로드 보안

| 방어 대상 | 구현 방법 |
|---|---|
| 허용되지 않은 파일 형식 | PNG, JPEG, PDF, TXT 확장자 허용 목록 |
| MIME 헤더 위조 | http.DetectContentType 및 형식별 마커 검사 |
| Path Traversal | 경로 구분자 및 비정상 파일명 거부, 원본 파일명을 저장 경로에서 제외 |
| 파일 덮어쓰기 | 128비트 난수 ID, 충돌 검사 |
| 저장소 고갈 | 파일당 10 MiB, 전체 100 MiB, 최대 100개, 동시 업로드 4건 |
| 무단 업로드 | 환경 변수로 관리하는 Bearer 토큰 |
| 장기 노출 | 24시간 만료 및 주기적 정리 |
| 브라우저 내 실행 | Content-Disposition: attachment, application/octet-stream, nosniff |

http.DetectContentType은 파일의 처음 512바이트를 기준으로 MIME을 추정합니다. 헤더에 적힌 MIME을 신뢰하지 않는 데 도움이 되지만 파일의 전체 구조나 악성코드까지 확인하는 것은 아닙니다. PDF 등은 정상 형식이어도 악성 콘텐츠를 포함할 수 있습니다.

파일 저장소는 웹 루트로 공개하지 않으며 디렉터리 권한 0700, 파일 권한 0600을 사용합니다. 저장소 경로는 단일 서버 프로세스 전용으로 가정합니다.

### 4.1 확장자와 MIME 타입을 함께 확인해야 하는 이유

파일의 확장자는 사용자가 바꿀 수 있고 multipart 파트의 Content-Type 역시 클라이언트가 지정할 수 있습니다. 따라서 이름이 PDF이거나 헤더가 application/pdf라는 이유만으로 PDF라고 판단해서는 안 됩니다.

```go
detected := strings.Split(http.DetectContentType(b), ";")[0]
switch strings.ToLower(filepath.Ext(name)) {
case ".pdf":
    return detected == "application/pdf" &&
        bytes.HasPrefix(b, []byte("%PDF-")) &&
        bytes.HasSuffix(bytes.TrimSpace(b), []byte("%%EOF"))
}
```

위는 실제 검증 함수의 PDF 분기를 발췌한 것입니다. PNG와 JPEG도 MIME 추정 및 끝 마커를 확인하고, TXT는 UTF-8과 제어문자를 검사합니다. 이러한 검증은 가벼운 형식 확인에 해당하며 완전한 PDF 파서나 이미지 디코더를 대체하지 않습니다.

### 4.2 Path Traversal 방어

Path Traversal은 파일명에 상위 디렉터리 표기나 경로 구분자를 포함하여 의도한 저장소 밖의 경로에 접근하려는 문제입니다. File Relay에서는 파일명에 슬래시, 역슬래시, 콜론, 연속된 점 등을 포함하지 못하게 하고, 실제 저장 시에는 사용자가 제공한 이름을 경로에 결합하지 않습니다. 단순 문자열 치환보다 저장 경로 자체를 사용자 입력에서 분리하는 것이 중요한 방어 설계입니다.

### 4.3 인증과 자원 제한

```go
got := sha256.Sum256([]byte(r.Header.Get("Authorization")))
want := sha256.Sum256([]byte("Bearer " + s.token))
if subtle.ConstantTimeCompare(got[:], want[:]) != 1 {
    fail(w, 401, "upload token required")
    return
}
```

인증은 파일 읽기 전에 수행합니다. 고정 길이 해시를 상수 시간 비교 함수에 전달해 비교 시간에 따른 정보 노출을 줄입니다. 토큰은 HTTPS를 통해 전달하고 코드나 게시글에 기록하지 않습니다. 링크 다운로드에는 업로드 인증을 요구하지 않으므로 공유 링크 자체를 비밀값처럼 취급해야 합니다.

동시 업로드 제한은 버퍼가 네 개인 channel로 구현하며, 전체 용량과 파일 수 검사 및 저장 작업은 뮤텍스로 보호합니다. 이는 단일 프로세스 환경에서 두 요청이 동시에 같은 저장소 상태를 기준으로 제한을 통과하는 문제를 줄입니다. IP별 요청 빈도 제한이나 분산 서버 환경의 동시성 제어까지 구현한 것은 아닙니다.

### 4.4 다운로드 보안 헤더

| 헤더 | 역할 |
|---|---|
| Content-Disposition: attachment | 브라우저가 파일을 다운로드하도록 유도 |
| Content-Type: application/octet-stream | 일반적인 바이너리 데이터로 제공 |
| X-Content-Type-Options: nosniff | 브라우저의 MIME 추측 제한 |
| Cache-Control: no-store | 응답 저장을 제한 |
| Referrer-Policy: no-referrer | 이후 요청에 참조 URL이 전달되는 것을 제한 |
| Content-Security-Policy | 페이지에서 허용되는 리소스와 연결 범위 제한 |

현재 HTML에 인라인 JavaScript와 CSS가 있어 CSP에 unsafe-inline 예외가 존재합니다. 향후 외부 스크립트 파일 또는 nonce 기반 정책으로 변경할 수 있습니다. 강제 다운로드나 보안 헤더가 사용자 기기에서 파일을 열 때의 안전까지 보장하는 것은 아닙니다.

## 5. 테스트와 재현

로컬 환경에서는 다음 명령으로 실행할 수 있습니다.

```sh
cd go-file-share
export UPLOAD_TOKEN="$(openssl rand -hex 32)"
go run .
```

동일한 토큰을 사용하여 다른 터미널에서 업로드합니다.

```sh
printf 'hello\n' > sample.txt
curl -f -H "Authorization: Bearer $UPLOAD_TOKEN" \
  -F 'file=@sample.txt' http://localhost:8080/api/upload
# 응답의 share_url을 복사하여 실제 URL을 사용
curl -f 'http://localhost:8080/d/실제_ID' -o downloaded.txt
cmp sample.txt downloaded.txt
```

외부 배포 환경에서는 localhost 대신 위의 서비스 HTTPS 주소를 이용하고, 배포 시 설정된 업로드 토큰을 사용합니다. 토큰은 공개 저장소와 블로그에 게시하지 않습니다.

자동 테스트 코드에는 다음 검증 케이스를 포함했습니다. 표의 HTTP 상태는 코드에서 기대하는 결과이며 배포 서버에 대한 측정 결과는 아닙니다.

| 테스트 | 기대 HTTP 상태 |
|---|---|
| 정상 TXT | 201 |
| 확장자와 실제 내용 불일치 | 415 |
| 정상 TXT에 잘못된 클라이언트 MIME 헤더 | 201 |
| 경로 구분자가 포함된 파일명 | 415 |
| 허용되지 않은 확장자 | 415 |
| 인증 누락 | 401 |
| 10 MiB 초과 파일 | 413 |
| 바이너리 TXT | 415 |
| 동일 이름 파일의 서로 다른 공유 URL | 201 |
| 정상 다운로드 및 재시작 후 다운로드 (동일 저장소) | 200 |
| 만료 링크 | 404 |

```sh
go test -v ./...
go test -race ./...
go vet ./...
```

### 5.1 자동 테스트의 구성

Go의 testing 패키지와 httptest를 이용하면 실제 네트워크 포트를 열지 않고 HTTP 요청과 응답을 검증할 수 있습니다. TestUploadPolicy는 정상 요청과 실패 요청을 표 기반으로 반복하고, TestDownloadRestartExpiry는 같은 파일명에 대한 서로 다른 ID 발급, 동일 저장소에서의 서버 재생성, 만료 처리 및 정리를 검사합니다.

예를 들어 내용이 일반 텍스트인데 확장자가 PDF인 입력은 415를 기대합니다. 반대로 실제 내용과 확장자가 TXT이고 클라이언트가 잘못된 MIME 헤더를 보내도 서버가 내용을 기준으로 판단하므로 허용합니다. 이는 헤더 불일치 자체를 무조건 거부하는 정책과는 구별됩니다.

go test -race는 실행 중 발생할 수 있는 데이터 경쟁을 탐지하는 도구이고, go vet은 의심스러운 Go 코드 패턴을 검사합니다. 두 도구를 사용하더라도 모든 동시성 오류나 보안 취약점이 없음을 증명하는 것은 아닙니다.

## 6. Render 무료 서버 배포

### 6.1 GitHub Pages와 Go 서버 분리

기존 OVAN.log는 Jekyll 기반 정적 블로그입니다. GitHub Pages는 Go 서버 프로세스를 실행하지 않으므로 코드와 블로그는 GitHub에, 실제 서버 실행은 Render에 두었습니다. 프로젝트 폴더는 Jekyll 빌드 제외 목록에 추가했습니다.

### 6.2 Docker 빌드와 실행

```dockerfile
FROM golang:1.25-alpine AS build
WORKDIR /src
COPY go.mod main.go index.html ./
RUN CGO_ENABLED=0 go build -trimpath -o /out/file-relay .

FROM alpine:3.23
RUN adduser -D -u 10001 app && mkdir -p /data && chown app:app /data
COPY --from=build /out/file-relay /usr/local/bin/file-relay
USER app
ENV DATA_DIR=/data LISTEN_ADDR=0.0.0.0:8080
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/file-relay"]
```

멀티 스테이지 빌드에서는 Go 컴파일러가 있는 환경에서 실행 파일을 만들고, 실행 단계에는 필요한 바이너리만 복사합니다. 컨테이너는 비루트 사용자로 실행하도록 구성했습니다. 이 설정은 프로세스 권한을 줄이지만 컨테이너 자체가 완전한 보안 경계라는 뜻은 아닙니다.

### 6.3 배포 설정

GitHub Pages는 정적 사이트이므로 Go 서버는 별도의 Render 웹 서비스에 배포했습니다. Docker 멀티 스테이지 빌드로 실행 파일을 생성하고 런타임 컨테이너에서는 비루트 사용자로 실행합니다.

| 항목 | 구성 |
|---|---|
| 호스팅 | Render Free |
| 지역 | Singapore |
| 배포 브랜치 | mission/go-file-share |
| 컨테이너 | Docker |
| 서버 주소 | 0.0.0.0:8080 |
| 외부 연결 | HTTPS |
| 유료 디스크 및 DB | 사용하지 않음 |

최초 배포에서 Go 컴파일, Docker 이미지 업로드, 서버 실행을 확인했습니다. Render가 8080 포트를 감지한 뒤 네트워크 설정을 갱신했고, 최종 배포 상태가 live로 바뀌었습니다. 2026년 12월 1일 브라우저에서 실제 서비스의 파일 선택, 업로드 토큰 입력, 공유 링크 생성 버튼이 표시되는 것을 확인했습니다. 이후 사용자가 실제 웹 UI에서 업로드 토큰을 입력하고 파일 업로드와 공유 링크 다운로드를 확인했다고 보고했습니다. 이후 Windows PowerShell에서 curl.exe로 실제 HTTPS 서버에 업로드하고 반환된 공유 URL을 통해 다운로드했습니다. 사용자 실행 화면을 근거로 결과를 기록합니다. HTTP 상태 코드 원문은 별도로 출력하지 않았습니다.

| 외부 환경 확인 항목 | 확인 결과 |
|---|---|
| Render 배포 상태 | Live (배포 기록 확인) |
| HTTPS 메인 페이지 | 정상 표시 (사용자 화면 확인) |
| 웹 UI 업로드 및 공유 링크 다운로드 | 사용자 확인 |
| 외부 curl 파일 업로드 및 공유 링크 발급 | 성공 (17 bytes) |
| 외부 curl 다운로드 | 성공 (17 bytes) |
| 원본과 다운로드 파일의 SHA-256 해시 비교 | True |

![Render 배포 성공 화면 발췌](/assets/img/go-file-relay/deploy.png)

*그림 2. Render 배포 관리 화면의 실제 캡처 발췌. 최초 배포의 성공 및 실행 상태를 확인했습니다.*

### 외부 curl 왕복 실험 (2026-12-01)

Windows PowerShell에서 다음 명령을 순서대로 실행했습니다. 토큰은 입력 시 화면에 표시되지 않도록 아래 재현 명령에서는 SecureString을 사용합니다.

```powershell
"File Relay Test" | Set-Content test.txt
$secret = Read-Host "Upload Token" -AsSecureString
$token = [System.Net.NetworkCredential]::new('', $secret).Password
$result = curl.exe -fsS -H "Authorization: Bearer $token" -F "file=@test.txt" "https://grace0409-file-relay.onrender.com/api/upload" | ConvertFrom-Json
$result
curl.exe -fL $result.share_url -o downloaded.txt
Get-Content downloaded.txt
(Get-FileHash test.txt).Hash -eq (Get-FileHash downloaded.txt).Hash
Remove-Variable token,secret
```

#### 1) 파일 업로드와 응답 확인

![PowerShell curl 업로드 결과](/assets/img/go-file-relay/upload.png)

*그림 3. 외부 HTTPS 서버에 업로드한 결과. 실제 공유 ID는 가리고, 응답의 파일명·크기·만료 시각을 남겼습니다.*

실제 실행 결과에서 파일명은 `test.txt`, 크기는 `17` bytes, 만료 시각은 `2026-12-02T09:42:28.62329291Z`(UTC)였습니다. 반환된 공유 링크를 사용한 다운로드에서 17 bytes를 수신했으며, 파일 내용과 해시 비교 결과는 다음과 같습니다.

```text
File Relay Test
True
```

#### 2) 다운로드와 내용 확인

![PowerShell curl 다운로드 결과](/assets/img/go-file-relay/download.png)

*그림 4. 반환된 공유 URL을 이용하여 파일을 다운로드한 실제 화면. 17바이트 수신과 텍스트 내용을 확인할 수 있습니다.*

#### 3) SHA-256 해시 비교

![PowerShell SHA-256 비교 결과](/assets/img/go-file-relay/hash.png)

*그림 5. Get-FileHash로 원본과 다운로드 파일을 비교한 결과 True가 출력되었습니다.*

해시가 일치해 이번 테스트 파일이 전송 전후 동일함을 확인했습니다. 이것은 해당 파일의 무결성 검증 결과이며 모든 파일 유형이나 보안 공격에 대한 검증을 의미하지 않습니다. 업로드 토큰과 실제 공유 ID는 공개 기록에서 제외했습니다.

평가자가 직접 업로드 기능을 시험하려면 업로드 토큰을 비공개로 전달해야 합니다.

무료 서버의 로컬 파일시스템은 영구 저장소가 아닙니다. 휴면, 재시작, 재배포 시 파일과 메타데이터가 삭제될 수 있으므로 24시간은 최대 링크 유효 기간이지 보관을 보장하는 시간이 아닙니다.

### 6.4 실행 중 발생한 문제와 해결

첫 배포에서는 Render가 8080 포트를 새로 감지하면서 네트워크 구성을 갱신하고 서버를 재시작했습니다. 로그에 listening 메시지가 나온 것과 외부 URL이 실제로 동작하는 것은 별개이므로 최종 live 상태와 브라우저 접속을 모두 확인했습니다.

PowerShell에서는 처음에 Read-Host의 따옴표 안에 토큰 값을 넣는 실수가 있었습니다. Read-Host의 인자는 사용자에게 표시할 안내 문구이고 실제 입력은 다음 프롬프트에서 받아야 합니다. 그 결과 다음 명령이 토큰 값으로 처리되어 업로드 응답 변수가 비어 있었고, 다운로드에서 no URL specified 오류가 발생했습니다. 안내 문구와 실제 입력을 분리한 뒤 재실행하자 업로드 및 다운로드가 성공했습니다. 공개 기록에서는 토큰을 노출하지 않도록 보안 입력 예제로 수정했습니다.

## 7. 정리 및 한계

이번 구현의 핵심은 사용자가 보내는 파일명과 MIME 헤더를 그대로 신뢰하면 안 된다는 점, 파일 저장 경로와 표시 이름을 분리해야 한다는 점, 그리고 공유 URL 자체도 접근 권한을 나타낸다는 점입니다. 운영 수준의 악성코드 검사, 사용자별 인증, 다운로드 대역폭 제한, 영구 저장소와 모니터링은 추가 과제입니다.

### 7.1 추가 개선 계획

| 우선순위 | 개선 항목 | 이유 |
|---|---|---|
| 높음 | 사용자별 인증 및 토큰 교체 | 공용 토큰 노출 시 피해 범위 제한 |
| 높음 | 영구 저장소 | 무료 서버 재시작 후 데이터 유실 해결 |
| 높음 | 파일 내용 검사 강화 | 마커 기반 검증의 한계 보완 |
| 중간 | IP별 및 사용자별 요청 제한 | 반복 요청 및 저장소 남용 완화 |
| 중간 | 다운로드 감사 로그와 대역폭 제한 | 공유 링크 악용 탐지 및 자원 관리 |
| 중간 | PNG/JPEG/PDF별 실제 외부 테스트 확대 | 단일 TXT 실험의 검증 범위 확장 |

이번 프로젝트에서 확인한 사실은 파일 공유 기능의 구현과 실제 외부 TXT 왕복 전송입니다. 보안 정책에 대한 자동 테스트와 실제 외부 공격 검증은 구분해야 하며, 장기 운영 서비스의 안정성까지 평가한 것은 아닙니다.

참고: [OWASP File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html), [Go net/http](https://pkg.go.dev/net/http), [Render Free](https://render.com/docs/free).
