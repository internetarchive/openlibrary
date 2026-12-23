package main

import (
	"log"
	"net/smtp"
	"strings"
)

var (
	smtpAddr  = "127.0.0.1:1025"
	publicURL = "http://localhost:8080"
)

const mailFooter = "\n\n--\nLocal stand-in for an email the Internet Archive sends. The real wording differs.\n"

// sendMail stands in for the emails IA sends itself. A failure is only logged, with the
// text, so signing up still works without mailpit.
func sendMail(to, subject, body string) {
	message := strings.Join([]string{
		`From: "Internet Archive (dev mock)" <noreply@archive.org>`,
		"To: " + to,
		"Subject: " + subject,
		"Content-Type: text/plain; charset=utf-8",
		"",
		body + mailFooter,
	}, "\n")
	message = strings.ReplaceAll(message, "\n", "\r\n")
	// Also refuses an address with a line break, which could add headers
	if err := smtp.SendMail(smtpAddr, nil, "noreply@archive.org", []string{to}, []byte(message)); err != nil {
		log.Printf("could not send %q to %q: %v. It said:\n%s", subject, to, err, body)
	}
}
