package main

import (
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io/fs"
	"log"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"
)

const (
	devOTP = "123456"
	// Rejected for every email, so the login form's error path can be reached
	devBadPassword = "bad_password"
)

type account struct {
	Email           string `json:"email"`
	Screenname      string `json:"screenname"`
	Verified        bool   `json:"verified"`
	Token           string `json:"token"`
	S3Access        string `json:"s3_access"`
	S3Secret        string `json:"s3_secret"`
	Salt            []byte `json:"salt"`
	PasswordHash    []byte `json:"password_hash"`
	ActivationToken string `json:"activation_token"`
}

func (a account) itemname() string { return "@" + a.Screenname }

// admin is /people/openlibrary, the seeded admin. Logging in with any email that nobody
// signed up with gives this account.
var admin = account{
	Email:      "openlibrary@example.com",
	Screenname: "openlibrary",
	Verified:   true,
	Token:      "dev_placeholder_token",
	S3Access:   "foo",
	S3Secret:   "foo",
}

// Logging in calls "authenticate" and then "info" with the same email, so "info" has to
// know an unregistered email for a moment. Any longer and that email would look taken to
// the signup form.
const adminAliasPeriod = 30 * time.Second

// signups holds the accounts made with the signup form. Lock mu to use any of it.
var signups = struct {
	mu           sync.Mutex
	path         string // where accounts are saved; empty keeps them in memory only
	accounts     []*account
	adminAliases map[string]time.Time // emails that just logged in as the admin
}{adminAliases: map[string]time.Time{}}

func loadAccounts(path string) error {
	signups.path = path
	if path == "" {
		return nil
	}
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	return json.Unmarshal(data, &signups.accounts)
}

func saveAccounts() {
	if signups.path == "" {
		return
	}
	data, err := json.MarshalIndent(signups.accounts, "", "  ")
	// Written elsewhere first: a half-written file would stop the mock from starting
	if err == nil {
		err = os.WriteFile(signups.path+".new", data, 0o600)
	}
	if err == nil {
		err = os.Rename(signups.path+".new", signups.path)
	}
	if err != nil {
		log.Printf("accounts: could not save: %v", err)
	}
}

func findAccount(matches func(a *account) bool) *account {
	for _, a := range signups.accounts {
		if matches(a) {
			return a
		}
	}
	return nil
}

func findByEmail(email string) *account {
	return findAccount(func(a *account) bool { return a.Email == email })
}

func findByScreenname(name string) *account {
	return findAccount(func(a *account) bool { return strings.EqualFold(a.Screenname, name) })
}

func accountByKeys(access, secret string) (account, bool) {
	if access == admin.S3Access && secret == admin.S3Secret {
		return admin, true
	}
	signups.mu.Lock()
	defer signups.mu.Unlock()
	if a := findAccount(func(a *account) bool { return a.S3Access == access && a.S3Secret == secret }); a != nil {
		return *a, true
	}
	return account{}, false
}

func accountByItemname(itemname string) (account, bool) {
	signups.mu.Lock()
	defer signups.mu.Unlock()
	if a := findByScreenname(strings.TrimPrefix(itemname, "@")); a != nil {
		return *a, true
	}
	return account{}, false
}

func hashPassword(password string, salt []byte) []byte {
	hash, err := pbkdf2.Key(sha256.New, password, salt, 100_000, 32)
	if err != nil {
		panic(err) // only for invalid lengths, which are constant here
	}
	return hash
}

// xauthn mocks IA's account API. The client (InternetArchiveAccount.xauth in
// accounts/model.py) sends `op` in the query string and the rest as a JSON body,
// and reads "success", not "status", from the response.
func xauthn(w http.ResponseWriter, r *http.Request) {
	if !r.URL.Query().Has("op") {
		respond(w, 422, object{"detail": "missing query parameter: op"})
		return
	}
	op := queryParam(r, "op")
	body := jsonBody(r)
	email := strings.ToLower(strings.TrimSpace(textOr(body, "email", "")))
	password := textOr(body, "password", "")

	switch op {
	case "authenticate":
		respond(w, 200, authenticate(email, password))
	case "info":
		respond(w, 200, accountInfo(email, textOr(body, "itemname", "")))
	case "issue_otp":
		if email != "" {
			sendMail(email, "Your login code", "Your login code is: "+devOTP)
		}
		respond(w, 200, object{"success": true, "version": 1})
	case "redeem_otp":
		// The code is in the password field
		respond(w, 200, redeemOTP(email, password))
	case "issue_key":
		a := accountOrAdmin(email)
		if named, ok := accountByItemname(textOr(body, "itemname", "")); ok && email == "" {
			a = named
		}
		s3 := object{"access": a.S3Access, "secret": a.S3Secret}
		respond(w, 200, object{"success": true, "version": 1, "s3": s3, "ttl": 3600})
	case "create":
		respond(w, 200, createAccount(email, textOr(body, "screenname", ""), password))
	case "activate":
		respond(w, 200, activate(textOr(body, "token", ""), body["welcome-email"] == true))
	default:
		log.Printf("xauthn: unhandled op=%s", op)
		respond(w, 400, object{"success": false, "values": object{"reason": "unknown_op:" + op}})
	}
}

func xauthnSuccess(values object) object {
	return object{"success": true, "version": 1, "values": values}
}

func xauthnFailure(values object) object {
	return object{"success": false, "version": 1, "values": values}
}

func accountValues(a account) object {
	return object{
		"email":      a.Email,
		"screenname": a.Screenname,
		"itemname":   a.itemname(),
		"verified":   a.Verified,
		"locked":     false,
	}
}

// loginValues leaves out the S3 keys, which the site has to ask for with issue_key.
func loginValues(a account) object {
	values := accountValues(a)
	values["token"] = a.Token
	return values
}

// accountOrAdmin returns the account signed up with this email, or else the admin under
// this email.
func accountOrAdmin(email string) account {
	signups.mu.Lock()
	defer signups.mu.Unlock()
	if a := findByEmail(email); a != nil {
		return *a
	}
	a := admin
	if email != "" {
		a.Email = email
	}
	return a
}

func authenticate(email, password string) object {
	if password == "" || password == devBadPassword {
		return xauthnFailure(object{"reason": "bad_password"})
	}
	a := accountOrAdmin(email)
	if isSignup := a.PasswordHash != nil; isSignup {
		if subtle.ConstantTimeCompare(hashPassword(password, a.Salt), a.PasswordHash) == 0 {
			return xauthnFailure(object{"reason": "bad_password"})
		}
		if !a.Verified {
			return xauthnFailure(object{"reason": "account_not_verified"})
		}
	} else {
		signups.mu.Lock()
		signups.adminAliases[email] = time.Now()
		signups.mu.Unlock()
	}
	return xauthnSuccess(loginValues(a))
}

func redeemOTP(email, code string) object {
	if code != devOTP {
		return xauthnFailure(object{"reason": "invalid_otp"})
	}
	a := accountOrAdmin(email)
	if !a.Verified {
		return xauthnFailure(object{"reason": "account_not_verified"})
	}
	return xauthnSuccess(loginValues(a))
}

func accountInfo(email, itemname string) object {
	signups.mu.Lock()
	defer signups.mu.Unlock()
	a := findByEmail(email)
	if a == nil && itemname != "" {
		a = findByScreenname(strings.TrimPrefix(itemname, "@"))
	}
	if a == nil {
		isAlias := time.Since(signups.adminAliases[email]) < adminAliasPeriod
		isAdmin := email == admin.Email || (email == "" && (itemname == "" || itemname == admin.itemname()))
		if !isAlias && !isAdmin {
			// InternetArchiveAccount.get() reads empty values as "no account"
			return xauthnFailure(object{})
		}
		a = &admin
	}
	return xauthnSuccess(accountValues(*a))
}

func createAccount(email, screenname, password string) object {
	salt := []byte(rand.Text())
	a := &account{
		Email:           email,
		Screenname:      screenname,
		Token:           rand.Text(),
		S3Access:        rand.Text(),
		S3Secret:        rand.Text(),
		Salt:            salt,
		PasswordHash:    hashPassword(password, salt),
		ActivationToken: rand.Text(),
	}
	values, activationToken := accountValues(*a), a.ActivationToken
	if problem := addAccount(a, password); problem != nil {
		return xauthnFailure(problem)
	}
	link := publicURL + "/account/verify?t=" + activationToken
	sendMail(email, "Verify your Internet Archive account",
		"Hi "+screenname+",\n\nFinish creating your account by opening this link:\n\n"+link)
	return xauthnSuccess(values)
}

// addAccount saves a new account, or returns which field is wrong with it.
func addAccount(a *account, password string) object {
	signups.mu.Lock()
	defer signups.mu.Unlock()
	if a.Email == "" || a.Email == admin.Email || findByEmail(a.Email) != nil {
		return object{"email": "unavailable"}
	}
	if a.Screenname == "" || strings.EqualFold(a.Screenname, admin.Screenname) || findByScreenname(a.Screenname) != nil {
		return object{"screenname": "unavailable"}
	}
	if password == "" {
		return object{"password": "missing"}
	}
	signups.accounts = append(signups.accounts, a)
	saveAccounts()
	return nil
}

func activate(token string, sendWelcome bool) object {
	a, ok := useActivationToken(token)
	if !ok {
		return xauthnFailure(object{"reason": "invalid_token"})
	}
	if sendWelcome {
		sendMail(a.Email, "Welcome to the Internet Archive", "Hi "+a.Screenname+",\n\nYour account is ready.")
	}
	values := accountValues(a)
	values["token"] = a.Token
	return xauthnSuccess(values)
}

func useActivationToken(token string) (account, bool) {
	signups.mu.Lock()
	defer signups.mu.Unlock()
	a := findAccount(func(a *account) bool { return token != "" && a.ActivationToken == token })
	if a == nil {
		return account{}, false
	}
	a.Verified = true
	a.ActivationToken = ""
	saveAccounts()
	return *a, true
}

// s3auth checks an "Authorization: LOW access:secret" header. Like archive.org, it answers
// 200 even when it refuses the keys.
func s3auth(w http.ResponseWriter, r *http.Request) {
	credentials, isLow := strings.CutPrefix(r.Header.Get("Authorization"), "LOW ")
	access, secret, _ := strings.Cut(credentials, ":")
	a, ok := accountByKeys(access, secret)
	if !isLow || !ok {
		respond(w, 200, object{"authorized": false, "accesskey": access, "error": "The AWS Access Key Id you provided does not exist in our records."})
		return
	}
	respond(w, 200, object{
		"authorized": true,
		// audit_accounts() looks the account up by email using this value
		"username":   a.Email,
		"itemname":   a.itemname(),
		"email":      a.Email,
		"screenname": a.Screenname,
	})
}
