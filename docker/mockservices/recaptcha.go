package main

import (
	_ "embed"
	"net/http"
)

//go:embed recaptcha.js
var recaptchaScript []byte

func recaptchaJS(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "text/javascript; charset=utf-8")
	_, _ = w.Write(recaptchaScript)
}

func siteverify(w http.ResponseWriter, r *http.Request) {
	switch textOr(requestParams(r), "response", "") {
	case "mock-pass":
		respond(w, 200, object{"success": true})
	case "mock-outage":
		respond(w, 503, object{})
	case "":
		respond(w, 200, object{"success": false, "error-codes": []string{"missing-input-response"}})
	default:
		respond(w, 200, object{"success": false, "error-codes": []string{"invalid-input-response"}})
	}
}
