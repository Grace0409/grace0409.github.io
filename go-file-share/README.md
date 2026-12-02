# File Relay — Go 기반 파일 공유 서비스

Go 1.23 이상, 표준 라이브러리만 사용합니다. 단일 서버 프로세스에서 운영하는 학습용 프로젝트입니다.

## 로컬 실행 (Linux/macOS)

```sh
export UPLOAD_TOKEN="$(openssl rand -hex 32)"
go run .
```

http://localhost:8080 에 접속하고 위 토큰을 입력합니다. Windows PowerShell에서는 `$env:UPLOAD_TOKEN = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")` 후 `go run .`.

```sh
printf 'hello\n' > sample.txt
curl -f -H "Authorization: Bearer $UPLOAD_TOKEN" -F 'file=@sample.txt' http://localhost:8080/api/upload
# 응답의 share_url을 사용
curl -f 'http://localhost:8080/d/실제_ID' -o downloaded.txt
go test -v ./...
go test -race ./...
go vet ./...
```

## 배포

GitHub Pages는 Go 서버를 실행하지 않습니다. 별도 호스트에 배포합니다.
Render 등 Docker 호스트에서 저장소 및 작업 브랜치를 선택하고 Root Directory를 `go-file-share`로 설정합니다.
환경 변수:

- `UPLOAD_TOKEN`: 무작위 비밀값(32자 이상), 저장소에 커밋하지 않기.
- `PUBLIC_BASE_URL`: 호스트에서 발급된 HTTPS origin. 예: https://your-service.onrender.com (실제 주소로 교체).
- `LISTEN_ADDR`: 0.0.0.0:8080 (포트 8080에 연결되는 환경 기준).
- `DATA_DIR`: 전용 영구 디스크가 있다면 그 안의 data 경로. 임시 파일시스템은 재시작 시 파일이 삭제될 수 있음.

Health check: `/health`. 단일 인스턴스 사용. 배포 완료 후 외부 네트워크에서 웹 UI와 curl 양쪽을 테스트하고, 업로드 토큰은 담당자에게 비공개로 전달합니다. HTTPS와 역방향 프록시 로그의 공유 URL 마스킹은 운영 호스트에서 구성해야 합니다.

## 보안 설계와 제한

- 10 MiB/파일, 100 MiB/저장소, 100개 파일, 동시 업로드 4건, 24시간 만료.
- PNG/JPEG/PDF/TXT 허용 목록, 실제 내용 기반 MIME 추정 및 시작/끝 마커 검사. TXT는 UTF-8 및 제어문자 검사.
- 원본 이름은 경로로 쓰지 않으며 128비트 암호학적 난수 ID를 사용.
- 업로드 인증은 공용 Bearer 토큰. 다운로드는 링크 보유자에게 공개.
- 강제 다운로드, nosniff, no-store, no-referrer. 전용 저장소 및 파일 권한.
- 파일과 JSON 메타데이터를 임시 디렉터리에 저장 후 이름 변경. SQLite 대신 단순한 영속 JSON 사용.
- MIME/마커 검증은 악성코드 탐지나 완전한 파일 구문 검증이 아니다. PDF 등은 악성 내용을 담을 수 있으므로 신뢰할 수 있는 테스트 파일만 사용한다.
- IP별 요청 제한: 업로드 분당 20회, 다운로드 분당 120회, 업로드 토큰 인증 실패 10분에 5회(초과하면 10분 동안 429와 `Retry-After`). IPv6는 /64 단위로 묶는다.
- 역방향 프록시 뒤에서는 `TRUSTED_PROXY_HOPS`를 설정해야 한다. 기본값 0은 TCP 접속 주소만 믿으므로, 프록시 환경에서는 모든 사용자가 한 주소로 보인다. n이면 `X-Forwarded-For`의 오른쪽에서 n번째 값을 쓴다. 프록시 단계 수를 모르는 채 값을 크게 잡으면 헤더 위조로 제한을 피할 수 있다.
- 다운로드 대역폭 제한, 악성코드 검사, 사용자별 권한 및 모니터링은 추가 과제다.
- 2026-12-01에 Render 배포 환경에서 웹 UI 업로드와 다운로드, curl 업로드와 다운로드(TXT 파일의 SHA-256 일치)를 확인했다.

참고: https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html
