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

## 1. 프로젝트 구조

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

## 2. HTTP 서버와 파일 업로드

Go의 net/http에서는 ServeMux로 HTTP 메서드와 URL에 따라 요청을 처리합니다. 브라우저의 FormData나 curl의 -F 옵션은 multipart/form-data 요청을 생성합니다. 서버는 MultipartReader를 이용해 파일을 읽고, MaxBytesReader와 LimitReader로 요청과 파일 크기를 제한합니다. 클라이언트의 검증은 우회할 수 있기 때문에 실제 허용 여부는 서버에서 판단합니다.

```go
r.Body = http.MaxBytesReader(w, r.Body, maxFile+(64<<10))
mr, e := r.MultipartReader()
// 오류 및 파트 검증 생략
part, e := mr.NextPart()
b, e := io.ReadAll(io.LimitReader(part, maxFile+1))
```

위 코드는 주요 로직을 발췌한 것입니다. 전체 오류 처리는 저장소의 main.go를 참고하면 됩니다.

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

## 6. Render 무료 서버 배포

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

실제 실행 결과에서 파일명은 `test.txt`, 크기는 `17` bytes, 만료 시각은 `2026-12-02T09:42:28.62329291Z`(UTC)였습니다. 반환된 공유 링크를 사용한 다운로드에서 17 bytes를 수신했으며, 파일 내용과 해시 비교 결과는 다음과 같습니다.

```text
File Relay Test
True
```

해시가 일치해 이번 테스트 파일이 전송 전후 동일함을 확인했습니다. 이것은 해당 파일의 무결성 검증 결과이며 모든 파일 유형이나 보안 공격에 대한 검증을 의미하지 않습니다. 업로드 토큰과 실제 공유 ID는 공개 기록에서 제외했습니다.

평가자가 직접 업로드 기능을 시험하려면 업로드 토큰을 비공개로 전달해야 합니다.

무료 서버의 로컬 파일시스템은 영구 저장소가 아닙니다. 휴면, 재시작, 재배포 시 파일과 메타데이터가 삭제될 수 있으므로 24시간은 최대 링크 유효 기간이지 보관을 보장하는 시간이 아닙니다.

## 7. 정리 및 한계

이번 구현의 핵심은 사용자가 보내는 파일명과 MIME 헤더를 그대로 신뢰하면 안 된다는 점, 파일 저장 경로와 표시 이름을 분리해야 한다는 점, 그리고 공유 URL 자체도 접근 권한을 나타낸다는 점입니다. 운영 수준의 악성코드 검사, 사용자별 인증, 다운로드 대역폭 제한, 영구 저장소와 모니터링은 추가 과제입니다.

참고: [OWASP File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html), [Go net/http](https://pkg.go.dev/net/http), [Render Free](https://render.com/docs/free).
