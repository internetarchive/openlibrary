// Mock services for Open Library local development.
//
// Stands in for the external services the dev site would otherwise call:
// archive.org accounts, loans, waitlists and availability, reCAPTCHA, full-text
// search, Amazon PA-API and Matomo. conf/openlibrary.yml points the site at it.
//
// /fts/v1/search is implemented but NOT wired as the default: be-api.us.archive.org
// works fine for local dev. Point (plugin_inside) search_endpoint at
// http://mockservices:8090/fts/v1/search only to work offline or simulate a
// specific search response.
//
// Email goes to mailpit, which the container also runs. That includes stand-ins for the emails IA sends: verify your account, welcome, login code.
//
// Browsers reach the mock at http://localhost:8025, for the reCAPTCHA widget and the page
// that opens after borrowing. Any path the mock doesn't have goes to mailpit's inbox.
//
// Two environment variables: MOCK_ACCOUNTS_FILE is where signed-up accounts are saved, and
// OL_PUBLIC_URL is the site's address, for the links in those emails.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

type object = map[string]any

func main() {
	addr := flag.String("addr", ":8090", "address to listen on; port 0 picks a free one, which is logged")
	mailpit := flag.String("mailpit", "", "path of a mailpit binary to run alongside the mock")
	flag.StringVar(&smtpAddr, "smtp", smtpAddr, "address of the mail server to send emails to")
	healthcheck := flag.Bool("healthcheck", false, "check a mock already running on -addr, then exit")
	flag.Parse()

	if *healthcheck {
		checkHealth(*addr)
		return
	}
	if *mailpit != "" {
		go runMailpit(*mailpit)
	}

	if site := os.Getenv("OL_PUBLIC_URL"); site != "" {
		publicURL = site
	}
	if err := loadAccounts(os.Getenv("MOCK_ACCOUNTS_FILE")); err != nil {
		log.Fatalf("reading accounts: %v", err)
	}

	seedLoanChanges()
	go addLoanChangesForever()

	listener, err := net.Listen("tcp", *addr)
	if err != nil {
		log.Fatal(err)
	}
	log.Printf("listening on %s", listener.Addr())
	mux := newMux()
	if *mailpit != "" {
		mux.Handle("/", mailpitProxy())
	}
	log.Fatal(http.Serve(listener, logRequests(mux)))
}

func newMux() *http.ServeMux {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /services/xauthn/{$}", xauthn)
	mux.HandleFunc("GET /services/s3auth/{$}", s3auth)
	mux.HandleFunc("POST /services/loans/loan/{$}", loans)
	mux.HandleFunc("GET /services/loans/loan/{$}", loans)
	mux.HandleFunc("GET /services/availability/{$}", availabilityAPI)
	mux.HandleFunc("POST /services/availability/{$}", availabilityAPI)
	mux.HandleFunc("GET /services/borrow/{identifier}", borrowStatus)
	mux.HandleFunc("POST /matomo/index.php", matomo)
	mux.HandleFunc("POST /paapi5/getItems", amazonGetItems)
	mux.HandleFunc("GET /recaptcha/api.js", recaptchaJS)
	mux.HandleFunc("/recaptcha/api/siteverify", siteverify)
	mux.HandleFunc("GET /bookreader/BookReaderAuth.php", reader)
	mux.HandleFunc("GET /fts/v1/search", func(w http.ResponseWriter, _ *http.Request) {
		respond(w, 200, object{"hits": []any{}, "total": 0})
	})
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		respond(w, 200, object{"status": "ok", "service": "ol-mockservices"})
	})
	return mux
}

func amazonGetItems(w http.ResponseWriter, r *http.Request) {
	items := []object{}
	asins, _ := jsonBody(r)["ItemIds"].([]any)
	for _, asin := range asins {
		title := object{"DisplayValue": fmt.Sprintf("Mock Book (%v)", asin), "Label": "Title"}
		items = append(items, object{"ASIN": asin, "ItemInfo": object{"Title": title}})
	}
	respond(w, 200, object{"ItemsResult": object{"Items": items}})
}

func respond(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	encoder := json.NewEncoder(w)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(body); err != nil {
		log.Printf("writing response: %v", err)
	}
}

// jsonBody returns the request's JSON object, or an empty one if it has none.
func jsonBody(r *http.Request) object {
	body := object{}
	decoder := json.NewDecoder(r.Body)
	// Keeps numeric identifiers as written, not as floats
	decoder.UseNumber()
	if err := decoder.Decode(&body); err != nil || body == nil {
		return object{}
	}
	return body
}

// requestParams merges the query string with a form or JSON body. The body wins.
func requestParams(r *http.Request) object {
	params := object{}
	for key := range r.URL.Query() {
		params[key] = queryParam(r, key)
	}
	contentType := r.Header.Get("Content-Type")
	if strings.Contains(contentType, "application/json") {
		for key, value := range jsonBody(r) {
			params[key] = value
		}
	} else if strings.Contains(contentType, "form") {
		for key, value := range formBody(r) {
			params[key] = value
		}
	}
	return params
}

func formBody(r *http.Request) map[string]string {
	form := map[string]string{}
	// Its error only means the body isn't multipart; r.PostForm is filled in either way
	_ = r.ParseMultipartForm(1 << 20)
	for key, values := range r.PostForm {
		form[key] = values[len(values)-1]
	}
	return form
}

func queryParam(r *http.Request, key string) string {
	values := r.URL.Query()[key]
	if len(values) == 0 {
		return ""
	}
	return values[len(values)-1]
}

// text returns a parameter as a string, and whether it was given and isn't null.
func text(params object, key string) (string, bool) {
	value := params[key]
	if value == nil {
		return "", false
	}
	return fmt.Sprint(value), true
}

func textOr(params object, key, fallback string) string {
	if value, _ := text(params, key); value != "" {
		return value
	}
	return fallback
}

func intOr(value string, fallback int) (int, error) {
	if value == "" {
		return fallback, nil
	}
	return strconv.Atoi(strings.TrimSpace(value))
}

func logRequests(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		recorder := &statusRecorder{ResponseWriter: w, status: 200}
		next.ServeHTTP(recorder, r)
		log.Printf("%s %s %d", r.Method, r.URL.RequestURI(), recorder.status)
	})
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

// Unwrap lets mailpitProxy take over the connection for the inbox's websocket.
func (r *statusRecorder) Unwrap() http.ResponseWriter { return r.ResponseWriter }

func mailpitProxy() http.Handler {
	mailpitURL := &url.URL{Scheme: "http", Host: "127.0.0.1:8025"}
	return &httputil.ReverseProxy{Rewrite: func(r *httputil.ProxyRequest) {
		r.SetURL(mailpitURL)
		// mailpit refuses websockets whose Origin isn't the Host
		r.Out.Host = r.In.Host
	}}
}

func runMailpit(path string) {
	cmd := exec.Command(path, "--smtp", "0.0.0.0:1025", "--listen", "0.0.0.0:8025")
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	// Takes the container down with it, or the site's emails would vanish unnoticed
	log.Fatalf("mailpit exited: %v", cmd.Run())
}

func checkHealth(addr string) {
	client := http.Client{Timeout: 2 * time.Second}
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		log.Fatal(err)
	}
	if host == "" {
		host = "127.0.0.1"
	}
	resp, err := client.Get("http://" + net.JoinHostPort(host, port) + "/health")
	if err != nil {
		log.Fatal(err)
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	if resp.StatusCode != 200 {
		log.Fatalf("unhealthy: %s", resp.Status)
	}
}
