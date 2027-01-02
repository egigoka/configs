---
name: ipa-download-decrypt
description: Download an App Store IPA with ipatool and decrypt its FairPlay-encrypted binaries with DrWhax/unfairplay. Use when asked to fetch, decrypt, or inspect an iOS App Store app.
---

# Download and decrypt an IPA

Two tools: `ipatool` downloads the IPA, `unfairplay` recovers the FairPlay key on a jailbroken/decrypted-ready Mac setup and produces a plaintext IPA.

## Prerequisites

- `ipatool` (`brew install ipatool`)
- `unfairplay`: `git clone https://github.com/DrWhax/unfairplay` and build per its README (binary usually at `unfairplay/unfairplay`)
- Apple ID credentials plus the login keychain password (for `security unlock-keychain`)
- App Store bundle ID (e.g. `ru.doublegis.grymmobile`)

## 1. Authenticate ipatool

Unlock the login keychain first so ipatool can store its session:

```bash
security unlock-keychain -p "$KEYCHAIN_PASSWORD" ~/Library/Keychains/login.keychain-db
```

Sign in. Interactive:

```bash
ipatool auth login -e "$APPLE_ID" -p "$APPLE_PASSWORD"
```

Non-interactive, if a 2FA code is required:

```bash
ipatool --non-interactive auth login -e "$APPLE_ID" -p "$APPLE_PASSWORD" --auth-code "$2FA_CODE"
```

Check the session:

```bash
ipatool auth info
```

If login says `2FA code is required`, get a fresh code for the Apple ID and rerun with `--auth-code`. Never print passwords or codes in output.

## 2. Download the IPA

Look up the numeric App Store ID if you only have a bundle ID:

```bash
curl -s 'https://itunes.apple.com/lookup?bundleId=ru.doublegis.grymmobile'
```

Download:

```bash
mkdir -p ~/Developer/2gis && cd ~/Developer/2gis
ipatool download -b ru.doublegis.grymmobile --platform iphone --purchase -o App.ipa
```

`--purchase` is required when the Apple ID has not downloaded the app before. The IPA is still FairPlay-encrypted; verify by checking `LC_ENCRYPTION_INFO_64` `cryptid` is 1.

## 3. Recover FairPlay model

Unpack the IPA and point unfairplay at both the extracted `.app` and the original IPA:

```bash
unzip -q App.ipa -d extracted
APP=extracted/Payload/ru.doublegis.grymmobile.app

# unfairplay setup needs root; feed the sudo password from a file/stdin, not shell history
sudo -S -p '' /path/to/unfairplay/unfairplay setup \
  --app "$PWD/$APP" \
  --ipa "$PWD/App.ipa" < "$SUDO_PASSWORD_FILE"
```

A verified key prints `plaintext_verified=true`. The model is stored under `~/Library/Application Support/unfairplay/models/`.

## 4. Decrypt

```bash
/path/to/unfairplay/unfairplay decrypt \
  --input App.ipa \
  --output App.decrypted.ipa \
  --report decrypt-report.json
```

Optional: add `--strip-account-data` to remove Apple ID/account metadata from the output.

Verify:

```bash
cat decrypt-report.json
mkdir -p dec && unzip -q App.decrypted.ipa -d dec
otool -l dec/Payload/*.app/* | grep -A4 LC_ENCRYPTION_INFO_64
```

The report should show `PlaintextVerified=true` and the main binary's `cryptid` should be `0`. The decrypted app is now usable for static analysis or patching.

## Notes

- Never commit or echo credentials, 2FA codes, keychain passwords, or account metadata.
- `unfairplay decrypt` can run without sudo after the model is recovered.
- Some apps encrypt frameworks/extensions too; check every Mach-O under the `.app`.
