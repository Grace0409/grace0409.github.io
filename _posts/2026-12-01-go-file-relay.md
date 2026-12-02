---
title: "Go로 만든 파일 공유 서비스 File Relay와 업로드 보안"
description: Go로 파일 공유 서비스를 구현하고, 업로드 보안과 실제 외부 서버 배포 및 curl 테스트를 확인한 기록입니다.
date: 2026-12-01 18:00:00 +0900
category: dev
tags: [golang, backend, file-upload, web-security, render]
---

파일을 업로드하면 다른 사람에게 전달할 수 있는 링크가 만들어지는 서비스는 내부적으로 어떻게 동작할까요? Go를 익히면서 웹 백엔드와 파일 업로드 보안을 직접 다뤄 보고 싶어 간단한 파일 공유 서비스 **File Relay**를 만들었습니다. 파일을 올리면 24시간 동안 쓸 수 있는 공유 링크가 나옵니다.

웹 브라우저뿐 아니라 터미널에서도 파일을 주고받을 수 있도록 구성했고, Render 무료 서버에 배포한 뒤 실제 파일을 업로드하고 다운로드해 원본과 비교했습니다 :)

- [File Relay 서비스 체험](https://grace0409-file-relay.onrender.com/)
- [GitHub 전체 소스코드](https://github.com/Grace0409/grace0409.github.io/tree/main/go-file-share)

본문의 캡처 화면은 누르면 원본 크기로 볼 수 있습니다.

[![실제 배포된 File Relay 웹 UI](/assets/img/go-file-relay/site.png)](/assets/img/go-file-relay/site.png)

*실제 서비스 화면. 업로드 토큰과 파일을 입력하면 공유 링크가 생성됩니다.*

PNG, JPG, PDF, TXT 파일을 10 MiB까지 올릴 수 있습니다. 업로드에는 별도의 토큰이 필요하고, 다운로드는 공유 링크만 있으면 됩니다. 무료 서버라 휴면하거나 재시작하면 파일이 삭제될 수 있으니 중요한 파일을 보관하는 용도로는 맞지 않습니다.

---

## 1. 서비스 구조

처음에는 별도 데이터베이스를 사용하는 방식도 고려했지만, 목표는 HTTP 요청과 파일 처리 과정을 이해하는 것이었습니다. 그래서 Go 표준 라이브러리인 `net/http`로 서버를 만들고, 화면은 HTML과 JavaScript로 구성했습니다. 파일 정보는 별도 DB 대신 JSON으로 저장합니다.

```text
웹 브라우저 / curl
        ↓ HTTPS 요청
    Go 웹 서버
        ↓ 인증 및 파일 검증
  파일 저장 + 공유 링크 발급
        ↓
  링크를 통한 파일 다운로드
```

브라우저와 curl이 동일한 서버 API를 사용하기 때문에 파일 검증도 한 곳에서 처리할 수 있습니다.

| API | 역할 |
|---|---|
| GET / | 웹 화면 표시 |
| POST /api/upload | 파일 업로드, 공유 URL 발급 |
| GET /d/{id} | 공유 링크를 통한 다운로드 |
| GET /health | 서버 상태 확인 |

주요 코드는 `main.go`(서버), `index.html`(웹 화면), `main_test.go`(테스트), `Dockerfile`(배포 설정)로 구성했습니다.

## 2. 파일 업로드와 공유 링크 구현

### 파일을 서버로 보내는 방법

파일 업로드에는 `multipart/form-data`라는 HTTP 요청 형식을 사용합니다. 파일 이름과 내용 등을 여러 부분으로 나누어 전달할 수 있는 방식입니다. 브라우저에서는 JavaScript의 FormData, 터미널에서는 curl의 -F 옵션을 사용하면 됩니다.

Go 서버에서는 요청 경로에 따라 실행할 함수를 지정합니다.

```go
m := http.NewServeMux()
m.HandleFunc("POST /api/upload", s.upload)
m.HandleFunc("GET /d/{id}", s.download)
```

POST 요청이 들어오면 upload 함수가 파일을 검사하고 저장합니다. GET 요청이 들어오면 download 함수가 공유 ID를 찾아 해당 파일을 반환합니다.

파일을 읽기 전에 요청 크기를 제한하는 것도 중요합니다. 크기 제한이 없다면 큰 파일을 보내 서버의 메모리나 저장 공간을 소모시킬 수 있기 때문입니다. 실제 구현에서는 `http.MaxBytesReader`와 `io.LimitReader`로 요청과 파일 크기를 각각 제한했습니다.

### 공유 링크를 만드는 방법

파일 이름을 그대로 URL에 사용하면 이름이 겹치거나 다른 사람의 파일 이름을 추측할 수 있습니다. 이를 피하기 위해 Go의 `crypto/rand`로 16바이트의 암호학적 난수를 생성하고, 32자리 16진수 문자열로 변환했습니다.

```go
var random [16]byte
if _, e = rand.Read(random[:]); e != nil {
    fail(w, 500, "token generation failed")
    return
}
id := hex.EncodeToString(random[:])
```

이 ID는 공유 링크와 실제 저장 디렉터리 이름에 사용됩니다. 원본 파일 이름은 별도의 JSON 파일에 보관합니다.

```text
data/
└── [랜덤 ID]/
    ├── blob       실제 파일 데이터
    └── meta.json  원본 이름, 크기, 만료 시간
```

같은 이름의 파일을 여러 번 업로드해도 기존 파일을 덮어쓰지 않습니다. 다운로드 시에는 ID 형식과 만료 시간을 검사하며, 24시간이 지나면 접근을 거부하고 주기적으로 만료 파일을 정리합니다.

## 3. 파일 업로드 보안

가장 신경 쓴 부분입니다. 정상 파일을 저장하는 것 자체보다 어떤 입력을 믿지 않아야 하는지, 잘못된 입력을 어떻게 거부할 것인지가 핵심이었습니다.

### 확장자와 실제 파일 형식 확인

파일 이름이 sample.pdf라고 해서 실제로 PDF라는 보장은 없습니다. HTTP 요청에 적힌 MIME 타입(파일 종류를 나타내는 정보)도 사용자가 변경할 수 있습니다.

그래서 파일 확장자와 실제 내용을 함께 검사했습니다. 아래는 PDF 검증 코드의 일부입니다.

```go
detected := strings.Split(http.DetectContentType(b), ";")[0]

switch strings.ToLower(filepath.Ext(name)) {
case ".pdf":
    return detected == "application/pdf" &&
        bytes.HasPrefix(b, []byte("%PDF-")) &&
        bytes.HasSuffix(bytes.TrimSpace(b), []byte("%%EOF"))
}
```

`http.DetectContentType`은 파일의 처음 512바이트를 기준으로 종류를 추정합니다. PDF의 시작과 끝에 나타나는 형식 표지도 함께 검사하고, PNG, JPEG, TXT에도 각각의 허용 조건을 적용했습니다.

다만 이러한 검사는 파일 형식을 확인하는 방법이지, 파일 전체가 안전한지 검사하는 백신이나 완전한 파일 분석기는 아닙니다.

### 안전한 파일 경로와 접근 권한

사용자가 제공한 파일 이름을 서버 저장 경로로 그대로 사용하면, 의도하지 않은 디렉터리에 접근하는 Path Traversal 문제가 발생할 수 있습니다.

File Relay는 경로 구분자 등이 포함된 비정상 파일명을 거부하고, 실제 저장 경로를 서버가 생성한 랜덤 ID로 결정합니다. 파일 이름을 정제하는 것뿐 아니라 애초에 사용자 입력이 저장 위치를 결정하지 않도록 분리했습니다.

파일 이름 검사는 다음 조건으로 시작합니다.

```go
if name == "" || len(name) > 180 ||
    strings.ContainsAny(name, "/\\:") ||
    strings.HasPrefix(name, ".") ||
    strings.Contains(name, "..") ||
    !utf8.ValidString(name) {
    return false
}
for _, r := range name {
    if unicode.IsControl(r) {
        return false
    }
}
```

빈 이름과 180바이트를 넘는 이름, 슬래시, 역슬래시, 콜론이 들어간 이름, 점으로 시작하거나 `..`을 포함한 이름, 제어 문자가 섞인 이름을 거부합니다. Go의 `part.FileName()`은 경로를 떼고 마지막 이름만 돌려주기 때문에, 여기서는 `Content-Disposition` 헤더를 직접 해석해 원래 값을 검사합니다. 그래서 `../note.txt` 같은 요청은 이름을 고쳐서 받지 않고 거부합니다.

다운로드할 때는 URL의 ID가 32자리 16진수인지 먼저 확인합니다.

```go
var idPattern = regexp.MustCompile(`^[a-f0-9]{32}$`)

id := r.PathValue("id")
if !idPattern.MatchString(id) {
    http.NotFound(w, r)
    return
}
```

그 외에도 다음과 같은 보안 처리를 적용했습니다.

| 위험 요소 | 적용한 방어 방법 |
|---|---|
| 무단 업로드 | 비공개 Bearer 토큰 인증. 비교는 해시 값에 `subtle.ConstantTimeCompare`를 써서 응답 시간 차이로 토큰을 추측하지 못하게 함 |
| 토큰 무차별 대입과 요청 폭주 | IP별 요청 제한: 업로드 분당 20회, 다운로드 분당 120회, 토큰을 5번 틀리면 10분간 429 |
| 대용량 요청과 저장소 고갈 | 파일당 10 MiB, 전체 100 MiB, 최대 100개 파일 |
| 동시 업로드 과부하 | 최대 4건의 동시 업로드 허용 |
| 공유 링크 추측 및 파일 덮어쓰기 | 128비트 난수 ID와 충돌 검사 |
| 장기간 파일 노출 | 24시간 만료 및 자동 정리 |
| 브라우저 내 파일 실행 | 강제 다운로드 헤더와 MIME 추측 제한 |
| 응답 재사용과 정보 노출 | `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, 필요한 출처만 허용하는 CSP |
| 서버 침해 시 피해 범위 | 컨테이너를 비루트 사용자로 실행 |

파일과 디렉터리의 권한도 제한하고, 업로드 토큰은 소스코드가 아닌 서버 환경 변수에서 관리했습니다. 공유 링크 자체가 다운로드 권한을 의미하므로 링크 역시 함부로 공개하지 않아야 합니다.

## 4. 외부 서버 배포

기존 블로그는 GitHub Pages로 운영하고 있지만, GitHub Pages는 Go 서버를 실행할 수 없습니다. 따라서 소스코드는 GitHub에서 관리하고 실제 서버는 Render에 배포했습니다.

Docker를 사용해 Go 실행 파일을 빌드하고, 실행 컨테이너에서는 관리자 권한이 없는 사용자로 서버를 실행하도록 구성했습니다. Render Free 플랜의 Singapore 지역을 선택했고, 서버는 8080 포트에서 동작하며 외부에서는 HTTPS로 접속합니다. 유료 디스크나 DB는 만들지 않았습니다.

최초 배포 과정에서 Render가 8080 포트를 감지한 뒤 네트워크 설정을 갱신하면서 서버를 재시작했습니다. 서버가 실행됐다는 로그만 확인하지 않고, 최종 배포 상태가 Live로 표시되는 것과 외부 브라우저에서 실제 웹페이지가 열리는 것까지 확인했습니다.

[![Render 배포 성공 화면](/assets/img/go-file-relay/deploy.png)](/assets/img/go-file-relay/deploy.png)

*Render 최초 배포 성공 화면.*

## 5. 실제 업로드와 다운로드 테스트

브라우저에서 파일 업로드와 공유 링크를 이용한 다운로드를 확인한 뒤, Windows PowerShell에서도 같은 기능이 동작하는지 테스트했습니다. 실제 실행 캡처에서 토큰 및 공유 ID는 공개하지 않았습니다.

### curl로 파일 업로드하기

먼저 테스트 파일을 만들고 서버에 설정된 업로드 토큰을 입력합니다. 아래는 토큰이 화면에 그대로 표시되지 않도록 수정한 재현 명령입니다.

```powershell
"File Relay Test" | Set-Content test.txt
$secret = Read-Host "Upload Token" -AsSecureString
$token = [System.Net.NetworkCredential]::new('', $secret).Password

$result = curl.exe -fsS -H "Authorization: Bearer $token" -F "file=@test.txt" "https://grace0409-file-relay.onrender.com/api/upload" | ConvertFrom-Json
$result
```

[![PowerShell curl 업로드 결과](/assets/img/go-file-relay/upload.png)](/assets/img/go-file-relay/upload.png)

*test.txt 업로드 후 파일명, 17바이트 크기, 공유 URL과 만료 시간이 반환됐습니다.*

처음에는 PowerShell의 Read-Host 안내 문구에 토큰을 직접 넣는 바람에 다음 명령이 입력값으로 처리되는 오류가 발생했습니다. 안내 문구와 실제 토큰 입력을 구분해 다시 실행하니 정상적으로 업로드됐습니다.

### 공유 링크로 파일 다운로드하기

```powershell
curl.exe -fL $result.share_url -o downloaded.txt
Get-Content downloaded.txt
```

[![PowerShell curl 다운로드 결과](/assets/img/go-file-relay/download.png)](/assets/img/go-file-relay/download.png)

*17바이트를 수신했고, 원래 파일에 입력한 File Relay Test가 출력됐습니다.*

### 원본 파일과 비교하기

내용이 눈으로 보기에 같더라도 실제 바이트가 모두 동일한지 확인하기 위해 SHA-256 해시를 비교했습니다. 해시는 파일 내용을 바탕으로 계산한 고정 길이 값입니다.

```powershell
(Get-FileHash test.txt).Hash -eq (Get-FileHash downloaded.txt).Hash
Remove-Variable token,secret
```

[![SHA-256 해시 비교 결과](/assets/img/go-file-relay/hash.png)](/assets/img/go-file-relay/hash.png)

*비교 결과 True. 이번 테스트 파일이 전송 전후 동일함을 확인했습니다.*

### 비정상 요청도 검사하기

정상 파일 전송과 별도로 Go의 자동 테스트 코드에는 다음과 같은 보안 검증 사례를 포함했습니다.

| 테스트 입력 | 기대 결과 |
|---|---|
| 일반 텍스트를 PDF로 위장 | 415 (파일 형식 거부) |
| 경로 구분자가 포함된 파일명 | 415 (파일명 거부) |
| 인증 없이 업로드 | 401 (인증 필요) |
| 10 MiB 초과 파일 | 413 (용량 초과) |
| 만료된 공유 링크 | 404 (접근 불가) |

위 표는 자동 테스트에서 검사하도록 구성한 기대 응답입니다. 모든 비정상 요청을 외부 배포 서버에서 재현한 결과는 아닙니다.

2026년 12월 1일에 배포 서버로 토큰 없는 요청을 보내 본 결과도 있습니다. 상태 확인(`/health`)은 200, 인증 헤더 없는 업로드 요청은 401(`upload token required`), 존재하지 않는 공유 ID 다운로드는 404가 돌아왔습니다.

자동 테스트 코드와 로컬 실행 방법은 [프로젝트 README](https://github.com/Grace0409/grace0409.github.io/tree/main/go-file-share)를 참고하면 됩니다.

## 6. 마치며

만들어 보니 웹 화면과 curl은 같은 HTTP API에 요청을 보내는 두 가지 방법이었습니다. 특히 파일 이름과 MIME 헤더는 서버가 신뢰할 수 있는 값이 아니므로, 파일의 실제 내용과 저장 경로를 별도로 검증해야 한다는 점이 중요했습니다.

### Go에서 배운 점

웹 프레임워크 없이도 기본적인 백엔드를 만들 수 있습니다. Go 1.22부터 `http.ServeMux`가 `POST /api/upload`처럼 메서드를 함께 지정하고, `/d/{id}`의 값을 `r.PathValue`로 꺼내는 방식을 지원합니다.

오류는 반환값으로 받아 바로 처리합니다. 코드가 길어지지만 어느 단계에서 어떤 상태 코드를 돌려줄지 드러납니다. 예를 들어 `errors.As`로 요청 크기 초과를 구분해 413을 응답합니다. 자원 정리는 `defer`에 맡겨서, 업로드가 중간에 실패해도 임시 디렉터리가 지워지고 업로드 자리가 반납되도록 했습니다.

동시성 도구는 쓰임새가 서로 달랐습니다.

- 크기 4의 버퍼 채널: 동시 업로드 수를 제한하고, 자리가 없으면 `select`의 `default`에서 429를 응답합니다.
- `sync.Mutex`: 저장 용량 확인과 파일 저장 사이에 다른 요청이 끼어들지 못하게 묶습니다.
- 고루틴과 `time.Ticker`: 1분마다 만료 파일을 정리합니다.
- IP별 요청 제한: 주소를 키로 쓰는 `map`에 `Mutex`를 걸고 시간 창마다 횟수를 셉니다. 업로드는 분당 20회, 다운로드는 분당 120회이고, 토큰 인증에 5번 틀리면 10분 동안 429와 `Retry-After`를 응답합니다. IPv6는 /64 단위로 묶었습니다. 프록시 뒤에서는 `X-Forwarded-For`를 그대로 믿으면 헤더 위조로 제한을 피할 수 있어서, 환경 변수 `TRUSTED_PROXY_HOPS`로 오른쪽에서 몇 번째 값을 쓸지 정하게 했습니다.

배포와 테스트에도 표준 라이브러리가 쓸모 있었습니다. `//go:embed`로 HTML을 실행 파일에 담으면 파일 하나로 화면까지 제공할 수 있고, `httptest`를 쓰면 서버를 띄우지 않고 업로드 요청을 검사하는 테스트를 작성할 수 있습니다.

### 남은 과제

다만 실제 운영 서비스로 사용하기에는 아직 한계가 있습니다. 무료 서버가 휴면 또는 재시작되면 저장 파일이 사라질 수 있으며, 현재 형식 검증만으로 악성코드를 탐지할 수는 없습니다. IP별 요청 제한은 메모리 안의 고정 윈도 카운터로 단순하게 구현했습니다. 그래서 서버를 재시작하면 카운터가 초기화되고, 인스턴스를 여러 개로 늘리면 인스턴스마다 따로 셉니다. 공용 업로드 토큰을 사용자별 인증으로 바꾸고, 악성코드 검사와 영구 저장소를 추가하는 것이 다음 개선 과제입니다!

---

**참고 자료**

- [Go net/http 패키지](https://pkg.go.dev/net/http)
- [OWASP File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)
- [Render Free 서비스 안내](https://render.com/docs/free)
