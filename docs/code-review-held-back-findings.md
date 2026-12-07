# Reading held-back findings

When the [code review bot](code-review-bot.md) finds something that reads as security-sensitive, it
holds that part of the review back and asks a maintainer to look. The held-back text is never posted
or logged. The bot keeps it encrypted, so that only staff can read it.

The encryption is post-quantum: it uses ML-KEM-768 together with X25519, as TLS and OpenSSH now do,
so reading a file means breaking both. Everything uses Node's built-in `crypto`, so the repo's Node
(24 or newer) is all you need.

## The keys

There is one key pair, kept as two files:

- The **public key** is in this repo, in `.github/code_review_held_back_key.pem`. It can only lock
  things, so it's safe to publish. The bot uses it to encrypt.
- The **private key** unlocks them. It's in the private `olsystem` repo, in
  `etc/code_review_held_back_key.pem`, with Open Library's other secrets. It never goes into this
  repo or into GitHub Actions.

Each file holds two keys, one ML-KEM-768 and one X25519. The bot never has anything that can unlock
what it stores, so a prompt injection in a PR can't read it back, and anyone can download the
encrypted files without being able to read them.

To read held-back findings, save the private key to your computer once:

```sh
scripts/show_held_back_findings.mjs --get-key
```

It fetches the key from `olsystem` with your `gh` login and saves it to
`~/.config/openlibrary/held-back-key.pem`, readable only by you. It never overwrites a key you already
have. If `gh` isn't logged in, it tells you to run `gh auth login`. If your GitHub account can't
read `olsystem`, ask an Open Library maintainer for access. You can also copy the file from `olsystem`
yourself and `chmod 600` it.

## Reading them

The note on a review that held something back gives the command:

```sh
scripts/show_held_back_findings.mjs 14858
```

It finds the PR's encrypted files, newest first, downloads each and decrypts it with the private key,
printing what was held back on screen. The plain text is never written to disk.

Anyone can encrypt a file with the public key, and a fork PR's test run could upload one with the same
name. So the script shows only files from runs of the bot's own workflow, about this PR. It also strips
control characters, since the text is the model's and a PR can try to steer it. It needs `gh`, logged
in, and the repo's Node. Set `HELD_BACK_KEY` if you keep the key somewhere else.

The files are kept for 90 days, the most GitHub allows on a public repo.

## Finding them

While a held-back part blocks, the PR has the `Needs: Held-back Review` label. To list them:
[`is:pr is:open label:"Needs: Held-back Review"`](https://github.com/internetarchive/openlibrary/pulls?q=is%3Apr+is%3Aopen+label%3A%22Needs%3A+Held-back+Review%22).

## Clearing them

While a held-back part blocks, the PR's `code-review` check fails with "Feedback withheld for
maintainer review." Once you've read it and decided it's fine, or dealt with it:

```sh
scripts/show_held_back_findings.mjs 14858 --dismiss "Checked: the token is a test fixture"
```

It dismisses each of the bot's reviews that still blocks on a held-back part, with your reason, and
removes the label, and comments `@openlibrary-bot review` so the bot refreshes the check without
reviewing again. You need
permission to dismiss reviews, which maintainers have. The reason is public, so don't describe the
concern in it. Dismissing the review on GitHub and commenting `@openlibrary-bot review` yourself does
the same.

After that, the bot treats the PR as cleared. Its later reviews can't tell whether a new held-back part
is the concern you already checked, so a new one is still kept for staff and noted on the review, but
doesn't block. Concerns about code the PR adds are posted normally, and still block.

A held-back part on one of the bot's own PRs is in a COMMENT review, which GitHub can't dismiss; the
script says so.

## How the bot does it

In the `analyze` job, the gate step writes what it held back as Markdown and encrypts it in memory
with the public key from the base branch, so a PR can't swap in a key of its own
(`held_back.cjs`). The next step uploads the result, `held-back/held-back.json`, as the artifact
`code-review-held-back-<PR number>`. `analyze` may not install or run tools
(`code_review_status_gate.test.js`), so this uses only Node's `crypto`.

If there is no public key, or encrypting or uploading fails, the review is still posted and the note
leaves out the command: only the encrypted copy is lost. A review that is withheld whole because the
model's output was malformed isn't kept.

## Making and changing the keys

From the repo root, with the private key written outside the repo so it can't be committed here:

```sh
rm .github/code_review_held_back_key.pem
node .github/scripts/code_review/held_back.cjs keygen ~/code_review_held_back_key.pem .github/code_review_held_back_key.pem
```

It writes the private key readable only by you, and never overwrites an existing file. Commit the
private key to `olsystem/etc/` and delete your local copy. Commit the public key here in a PR.

Anyone who has copied the private key can read every file encrypted with it, including later ones.
When someone with a copy leaves, or a copy may have leaked, make a new pair the same way. Files
encrypted before then still need the old key, and they expire within 90 days.

## What stays public

- That something was held back, and roughly how much, from the file's size. The review and the
  `code-review` check already say that something was held back.
- The encrypted file. Anyone can download it, but only someone with the private key can read it.
