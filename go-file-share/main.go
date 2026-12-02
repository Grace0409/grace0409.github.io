package main

import (
 "bytes"
 "crypto/rand"
 "crypto/sha256"
 "crypto/subtle"
 "encoding/hex"
 "encoding/json"
 "errors"
 "fmt"
 "io"
 "log"
 "mime"
 "net"
 "net/http"
 "net/netip"
 "net/url"
 "os"
 "path/filepath"
 "regexp"
 "strconv"
 "strings"
 "sync"
 "time"
 "unicode"
 "unicode/utf8"
 _ "embed"
)

const maxFile = 10 << 20
const maxTotal = 100 << 20
const maxCount = 100
const ttl = 24 * time.Hour
var idPattern = regexp.MustCompile(`^[a-f0-9]{32}$`)
//go:embed index.html
var page string

type record struct { Name string `json:"name"`; Size int `json:"size"`; Expires time.Time `json:"expires"` }
type service struct { root, base, token string; mu sync.Mutex; slots chan struct{}; hops int; uploads, downloads, fails *limiter }

// limiter is a fixed-window counter per client key (IP address).
type window struct { count int; reset time.Time }
type limiter struct { mu sync.Mutex; max int; per time.Duration; m map[string]*window }
const maxTracked = 10000

func newLimiter(max int, per time.Duration) *limiter { return &limiter{max:max,per:per,m:map[string]*window{}} }

// take counts one request and reports whether it is still within the limit.
func (l *limiter) take(key string, now time.Time) (bool, time.Duration) {
 l.mu.Lock();defer l.mu.Unlock()
 if len(l.m)>=maxTracked { for k,w:=range l.m { if !now.Before(w.reset) { delete(l.m,k) } } }
 w:=l.m[key]
 if w==nil || !now.Before(w.reset) {
  if len(l.m)>=maxTracked { return false,l.per }
  w=&window{reset:now.Add(l.per)};l.m[key]=w
 }
 if w.count>=l.max { return false,w.reset.Sub(now) }
 w.count++;return true,0
}

// over reports whether the key already used up its limit, without counting.
func (l *limiter) over(key string, now time.Time) (bool, time.Duration) {
 l.mu.Lock();defer l.mu.Unlock()
 w:=l.m[key]
 if w==nil || !now.Before(w.reset) || w.count<l.max { return false,0 }
 return true,w.reset.Sub(now)
}

// clientKey returns the address used for rate limiting. By default only the
// TCP peer is trusted. With TRUSTED_PROXY_HOPS=n, the n-th entry from the right
// of X-Forwarded-For (added by our own proxies) is used instead.
func (s *service) clientKey(r *http.Request) string {
 host,_,e:=net.SplitHostPort(r.RemoteAddr);if e!=nil{host=r.RemoteAddr}
 if s.hops>0 {
  parts:=strings.Split(strings.Join(r.Header.Values("X-Forwarded-For"),","),",")
  if len(parts)>=s.hops { host=strings.TrimSpace(parts[len(parts)-s.hops]) }
 }
 a,e:=netip.ParseAddr(host);if e!=nil{return host}
 a=a.Unmap()
 if a.Is6() { if p,e:=a.Prefix(64);e==nil{return p.String()} }
 return a.String()
}

func tooMany(w http.ResponseWriter, wait time.Duration) {
 w.Header().Set("Retry-After",strconv.Itoa(int(wait.Seconds())+1))
 fail(w,429,"too many requests")
}

func newService(root, base, token string) (*service,error) {
 if len(token)<32 { return nil,errors.New("UPLOAD_TOKEN must be at least 32 characters") }
 u,e:=url.Parse(base); if e!=nil || u.Host=="" || u.User!=nil || u.RawQuery!="" || u.Fragment!="" || (u.Path!="" && u.Path!="/") || (u.Scheme!="https" && !(u.Scheme=="http" && (u.Hostname()=="localhost" || u.Hostname()=="127.0.0.1"))) { return nil,errors.New("PUBLIC_BASE_URL must be an HTTPS origin or local HTTP origin") }
 if e=os.MkdirAll(root,0700); e!=nil{return nil,e}; if e=os.Chmod(root,0700);e!=nil{return nil,e}
 return &service{root:root,base:strings.TrimRight(base,"/"),token:token,slots:make(chan struct{},4),uploads:newLimiter(20,time.Minute),downloads:newLimiter(120,time.Minute),fails:newLimiter(5,10*time.Minute)},nil
}
func (s *service) handler() http.Handler {
 m:=http.NewServeMux()
 m.HandleFunc("GET /{$}",func(w http.ResponseWriter,r *http.Request){w.Header().Set("Content-Type","text/html; charset=utf-8");io.WriteString(w,page)})
 m.HandleFunc("GET /health",func(w http.ResponseWriter,r *http.Request){io.WriteString(w,"ok\n")})
 m.HandleFunc("POST /api/upload",s.upload)
 m.HandleFunc("GET /d/{id}",s.download)
 return http.HandlerFunc(func(w http.ResponseWriter,r *http.Request){
  w.Header().Set("X-Content-Type-Options","nosniff");w.Header().Set("Referrer-Policy","no-referrer");w.Header().Set("Cache-Control","no-store");w.Header().Set("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
  m.ServeHTTP(w,r)
 })
}
func fail(w http.ResponseWriter,status int,msg string){ w.Header().Set("Content-Type","application/json");w.WriteHeader(status);json.NewEncoder(w).Encode(map[string]string{"error":msg}) }
func valid(name string,b []byte) bool {
 if name=="" || len(name)>180 || strings.ContainsAny(name,"/\\:") || strings.HasPrefix(name,".") || strings.Contains(name,"..") || !utf8.ValidString(name) {return false}
 for _,r:=range name {if unicode.IsControl(r) {return false}}
 if len(b)==0{return false}
 detected:=strings.Split(http.DetectContentType(b),";")[0]
 switch strings.ToLower(filepath.Ext(name)) {
 case ".png":return detected=="image/png" && bytes.HasSuffix(b,[]byte{0x49,0x45,0x4e,0x44,0xae,0x42,0x60,0x82})
 case ".jpg",".jpeg":return detected=="image/jpeg" && bytes.HasSuffix(b,[]byte{0xff,0xd9})
 case ".pdf":return detected=="application/pdf" && bytes.HasPrefix(b,[]byte("%PDF-")) && bytes.HasSuffix(bytes.TrimSpace(b),[]byte("%%EOF"))
 case ".txt":if detected!="text/plain" || !utf8.Valid(b) {return false};for _,r:=range string(b){if unicode.IsControl(r)&&r!='\n'&&r!='\r'&&r!='\t'{return false}};return true
 };return false
}
func (s *service) scan(now time.Time)(int,int,error){
 entries,e:=os.ReadDir(s.root);if e!=nil{return 0,0,e}; n,total:=0,0
 for _,ent:=range entries {if !ent.IsDir()||!idPattern.MatchString(ent.Name()){continue}; dir:=filepath.Join(s.root,ent.Name()); var rec record; b,e:=os.ReadFile(filepath.Join(dir,"meta.json"));if e!=nil{return 0,0,e};if e=json.Unmarshal(b,&rec);e!=nil||rec.Size<1||rec.Size>maxFile{return 0,0,errors.New("invalid metadata")};if !now.Before(rec.Expires){if e=os.RemoveAll(dir);e!=nil{return 0,0,e};continue}; n++;total+=rec.Size }
 return n,total,nil
}
func (s *service) upload(w http.ResponseWriter,r *http.Request){
 key,now0:=s.clientKey(r),time.Now()
 if blocked,wait:=s.fails.over(key,now0);blocked{tooMany(w,wait);return}
 if ok,wait:=s.uploads.take(key,now0);!ok{tooMany(w,wait);return}
 got,want:=sha256.Sum256([]byte(r.Header.Get("Authorization"))),sha256.Sum256([]byte("Bearer "+s.token));if subtle.ConstantTimeCompare(got[:],want[:])!=1 {s.fails.take(key,now0);fail(w,401,"upload token required");return}
 select {case s.slots<-struct{}{}:defer func(){<-s.slots}();default:fail(w,429,"too many concurrent uploads");return}
 r.Body=http.MaxBytesReader(w,r.Body,maxFile+(64<<10))
 mr,e:=r.MultipartReader();if e!=nil{fail(w,400,"multipart/form-data required");return}
 part,e:=mr.NextPart();if e!=nil{fail(w,400,"file part required");return};defer part.Close()
 _,params,e:=mime.ParseMediaType(part.Header.Get("Content-Disposition"));name:=params["filename"]
 if e!=nil||part.FormName()!="file"||name==""{fail(w,400,"one file field required");return}
 b,e:=io.ReadAll(io.LimitReader(part,maxFile+1));var tooBig *http.MaxBytesError;if len(b)>maxFile||errors.As(e,&tooBig){fail(w,413,"file too large");return};if e!=nil{fail(w,400,"invalid upload");return}
 if _,e=mr.NextPart();e!=io.EOF{if errors.As(e,&tooBig){fail(w,413,"request too large")}else{fail(w,400,"exactly one file required")};return}
 if !valid(name,b){fail(w,415,"file name or type not allowed");return}
 s.mu.Lock();defer s.mu.Unlock();now:=time.Now().UTC();n,total,e:=s.scan(now);if e!=nil{fail(w,500,"storage unavailable");return};if n>=maxCount||total+len(b)>maxTotal{fail(w,507,"storage quota exceeded");return}
 var random [16]byte;if _,e=rand.Read(random[:]);e!=nil{fail(w,500,"token generation failed");return};id:=hex.EncodeToString(random[:]);rec:=record{name,len(b),now.Add(ttl)}
 tmp,e:=os.MkdirTemp(s.root,".pending-");if e!=nil{fail(w,500,"storage unavailable");return};defer os.RemoveAll(tmp)
 meta,_:=json.Marshal(rec);if e=os.WriteFile(filepath.Join(tmp,"blob"),b,0600);e==nil{e=os.WriteFile(filepath.Join(tmp,"meta.json"),meta,0600)};if e==nil{dest:=filepath.Join(s.root,id);if _,se:=os.Lstat(dest);!os.IsNotExist(se){e=errors.New("token collision or storage error")}else{e=os.Rename(tmp,dest)}};if e!=nil{fail(w,500,"storage unavailable");return}
 w.Header().Set("Content-Type","application/json");w.WriteHeader(201);json.NewEncoder(w).Encode(map[string]any{"filename":name,"size":len(b),"share_url":s.base+"/d/"+id,"expires_at":rec.Expires})
}
func (s *service) download(w http.ResponseWriter,r *http.Request){
 if ok,wait:=s.downloads.take(s.clientKey(r),time.Now());!ok{tooMany(w,wait);return}
 id:=r.PathValue("id");if !idPattern.MatchString(id){http.NotFound(w,r);return};s.mu.Lock();dir:=filepath.Join(s.root,id);b,e:=os.ReadFile(filepath.Join(dir,"meta.json"));var rec record
 if e!=nil||json.Unmarshal(b,&rec)!=nil||!time.Now().Before(rec.Expires){s.mu.Unlock();http.NotFound(w,r);return};f,e:=os.Open(filepath.Join(dir,"blob"));s.mu.Unlock();if e!=nil{http.NotFound(w,r);return};defer f.Close()
 w.Header().Set("Content-Type","application/octet-stream");w.Header().Set("Content-Disposition",mime.FormatMediaType("attachment",map[string]string{"filename":rec.Name}));w.Header().Set("Content-Length",fmt.Sprint(rec.Size));if r.Method!="HEAD"{io.Copy(w,f)}
}
func env(k,d string)string{if v:=os.Getenv(k);v!=""{return v};return d}
func main(){
 s,e:=newService(env("DATA_DIR","data"),env("PUBLIC_BASE_URL","http://localhost:8080"),os.Getenv("UPLOAD_TOKEN"));if e!=nil{log.Fatal(e)}
 if h:=env("TRUSTED_PROXY_HOPS","0");h!="0"{n,e:=strconv.Atoi(h);if e!=nil||n<0||n>5{log.Fatal("TRUSTED_PROXY_HOPS must be 0-5")};s.hops=n}
 // Recover abandoned temporary directories on startup; use a single process per data directory.
 entries,e:=os.ReadDir(s.root);if e!=nil{log.Fatal(e)};for _,ent:=range entries{if ent.IsDir()&&strings.HasPrefix(ent.Name(),".pending-"){if e=os.RemoveAll(filepath.Join(s.root,ent.Name()));e!=nil{log.Fatal(e)}}}
 go func(){t:=time.NewTicker(time.Minute);defer t.Stop();for now:=range t.C{s.mu.Lock();_,_,e:=s.scan(now);s.mu.Unlock();if e!=nil{log.Print("cleanup failed")}}}()
 addr:=env("LISTEN_ADDR","127.0.0.1:"+env("PORT","8080"));log.Print("listening on ",addr);log.Fatal((&http.Server{Addr:addr,Handler:s.handler(),ReadHeaderTimeout:5*time.Second,ReadTimeout:30*time.Second,WriteTimeout:45*time.Second,IdleTimeout:60*time.Second,MaxHeaderBytes:16<<10}).ListenAndServe())
}
