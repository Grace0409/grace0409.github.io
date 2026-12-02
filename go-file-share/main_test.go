package main
import("bytes";"encoding/json";"mime/multipart";"net/http";"net/http/httptest";"net/textproto";"os";"path/filepath";"strings";"testing";"time")
const token="01234567890123456789012345678901"
func post(h http.Handler,name,typ string,data []byte,auth bool)*httptest.ResponseRecorder{var b bytes.Buffer;m:=multipart.NewWriter(&b);hdr:=make(textproto.MIMEHeader);hdr.Set("Content-Disposition",`form-data; name="file"; filename="`+name+`"`);hdr.Set("Content-Type",typ);p,_:=m.CreatePart(hdr);p.Write(data);m.Close();r:=httptest.NewRequest("POST","/api/upload",&b);r.Header.Set("Content-Type",m.FormDataContentType());if auth{r.Header.Set("Authorization","Bearer "+token)};w:=httptest.NewRecorder();h.ServeHTTP(w,r);return w}
func TestUploadPolicy(t *testing.T){s,e:=newService(t.TempDir(),"http://localhost:8080",token);if e!=nil{t.Fatal(e)};h:=s.handler();for _,c:=range []struct{name,typ string;b []byte;auth bool;want int}{{"note.txt","text/plain",[]byte("hello"),true,201},{"fake.pdf","application/pdf",[]byte("hello"),true,415},{"note.txt","image/png",[]byte("hello"),true,201},{"../note.txt","text/plain",[]byte("hello"),true,415},{"x.exe","text/plain",[]byte("hello"),true,415},{"x.txt","text/plain",[]byte("hello"),false,401},{"large.txt","text/plain",bytes.Repeat([]byte("a"),maxFile+1),true,413},{"x.txt","text/plain",[]byte{0,1},true,415}}{w:=post(h,c.name,c.typ,c.b,c.auth);if w.Code!=c.want{t.Errorf("%s: got %d want %d: %s",c.name,w.Code,c.want,w.Body)}}}
func TestDownloadRestartExpiry(t *testing.T){root:=t.TempDir();s,_:=newService(root,"http://localhost:8080",token);a:=post(s.handler(),"note.txt","text/plain",[]byte("first"),true);b:=post(s.handler(),"note.txt","text/plain",[]byte("second"),true);var x,y map[string]any;json.Unmarshal(a.Body.Bytes(),&x);json.Unmarshal(b.Body.Bytes(),&y);if a.Code!=201||b.Code!=201||x["share_url"]==y["share_url"]{t.Fatal("upload or unique id failed")};path:=strings.TrimPrefix(x["share_url"].(string),s.base);s,_=newService(root,s.base,token);w:=httptest.NewRecorder();s.handler().ServeHTTP(w,httptest.NewRequest("GET",path,nil));if w.Code!=200||w.Body.String()!="first"||!strings.HasPrefix(w.Header().Get("Content-Disposition"),"attachment")||w.Header().Get("X-Content-Type-Options")!="nosniff"{t.Fatal("download failed",w.Code,w.Body)};dir:=filepath.Join(root,strings.TrimPrefix(path,"/d/"));m,_:=json.Marshal(record{"note.txt",5,time.Now().Add(-time.Second)});os.WriteFile(filepath.Join(dir,"meta.json"),m,0600);w=httptest.NewRecorder();s.handler().ServeHTTP(w,httptest.NewRequest("GET",path,nil));if w.Code!=404{t.Fatal("expired link accepted")};s.mu.Lock();_,_,e:=s.scan(time.Now());s.mu.Unlock();if e!=nil{t.Fatal(e)};if _,e=os.Stat(dir);!os.IsNotExist(e){t.Fatal("expired directory not deleted")}}
func TestFailedAuthLockout(t *testing.T){
 s,_:=newService(t.TempDir(),"http://localhost:8080",token);h:=s.handler()
 for i:=0;i<5;i++{if w:=post(h,"x.txt","text/plain",[]byte("a"),false);w.Code!=401{t.Fatalf("attempt %d: got %d want 401",i,w.Code)}}
 w:=post(h,"x.txt","text/plain",[]byte("a"),true)
 if w.Code!=429||w.Header().Get("Retry-After")==""{t.Fatalf("lockout not applied: %d",w.Code)}
}
func TestUploadRateLimit(t *testing.T){
 s,_:=newService(t.TempDir(),"http://localhost:8080",token);h:=s.handler()
 for i:=0;i<20;i++{if w:=post(h,"x.txt","text/plain",[]byte("a"),true);w.Code!=201{t.Fatalf("upload %d: got %d",i,w.Code)}}
 if w:=post(h,"x.txt","text/plain",[]byte("a"),true);w.Code!=429{t.Fatalf("21st upload: got %d want 429",w.Code)}
}
func TestLimiterWindow(t *testing.T){
 l:=newLimiter(2,time.Minute);now:=time.Now()
 for i:=0;i<2;i++{if ok,_:=l.take("a",now);!ok{t.Fatal("within limit rejected")}}
 if ok,_:=l.take("a",now);ok{t.Fatal("over limit accepted")}
 if ok,_:=l.take("b",now);!ok{t.Fatal("other key affected")}
 if ok,_:=l.take("a",now.Add(time.Minute+time.Second));!ok{t.Fatal("window did not reset")}
}
func TestClientKey(t *testing.T){
 s,_:=newService(t.TempDir(),"http://localhost:8080",token)
 r:=httptest.NewRequest("GET","/",nil);r.RemoteAddr="10.0.0.1:5000";r.Header.Set("X-Forwarded-For","1.1.1.1, 2.2.2.2")
 if k:=s.clientKey(r);k!="10.0.0.1"{t.Fatalf("spoofed header trusted: %s",k)}
 s.hops=1
 if k:=s.clientKey(r);k!="2.2.2.2"{t.Fatalf("hops=1: %s",k)}
 s.hops=2
 if k:=s.clientKey(r);k!="1.1.1.1"{t.Fatalf("hops=2: %s",k)}
 s.hops=0;r.RemoteAddr="[2001:db8::1:2:3:4]:5000"
 if k:=s.clientKey(r);k!="2001:db8::/64"{t.Fatalf("ipv6: %s",k)}
}
