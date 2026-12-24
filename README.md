# Castwerk

Your own broadcasting station for social media. Write a post once, choose accounts, pick a time. Castwerk runs at home
in one container, posts to 16 platforms by itself, and costs nothing: no subscription, no paid API, no account limit.

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/K3K314GUP)

![The planner of Castwerk](docs/images/planner.png)

* **Stories, reels, Shorts, wide videos, carousels, threads, polls, documents, Pins, link posts.** Images and videos, wherever a platform takes them.
* **Calendar and queue.** Fixed times, posting slots per brand, repeats, drafts, drag and drop.
* **Several accounts of every platform,** grouped into brands. Each account has its own separate browser, so they never mix.
* **One file fits everywhere.** Castwerk crops, adds borders, converts and shrinks per platform, also photos (HEIC) and HDR videos of an iPhone. It removes GPS position and phone model.
* **You sign in yourself,** in a real browser window inside the web interface, with your second factor. Castwerk never sees your password.
* **Never twice.** If it is unclear whether a post went out, Castwerk asks you and does not try again by itself.
* **An API for your scripts,** with keys you can revoke: [docs/API.md](docs/API.md).
* **Works on the phone,** in light and dark.

| Write once, see every version | All accounts in one place | On the phone |
|---|---|---|
| ![Writing a post](docs/images/composer.png) | ![Accounts in dark mode](docs/images/accounts-dark.png) | ![The planner on a phone](docs/images/phone.png) |

## What it can post

| Platform | What | How | By default |
|---|---|---|---|
| Instagram | photo or video, carousel, reel, story with link, poll and highlight | your browser session | automatic |
| TikTok | video, photo carousel; story through a phone | TikTok Studio | automatic, story: you tap |
| YouTube | wide video, Short, community post, poll | YouTube Studio | automatic |
| Facebook | post, reel, story, on your profile or Page | website | automatic |
| Threads | post, thread, poll | website | automatic |
| Pinterest | Pin | website | automatic |
| X | post, thread, poll | website | you press the button |
| Reddit | text, link, images or video, with flair | website | you press the button |
| Ko-fi | short update, up to 8 images, blog post | website | you press the button |
| LinkedIn | post, poll, document (PDF, or your pictures as its pages), on your profile or company page | website | you press the button |
| Snapchat | public story, Spotlight | website | you press the button |
| Twitch | story | phone app | you tap |
| Discord, Telegram, Bluesky, Mastodon | messages, posts, threads, polls (not on Bluesky) | free official access | automatic |

**You press the button** means: at the planned time Castwerk opens the page, fills in everything and tells you. You look,
press the button in the live window, done. You can switch every account to automatic and back.

### Read this first

Most platforms offer no free way for programs to post, and their terms forbid automating the website. Castwerk works
with your own browser and your own account, at a human pace, and does not disguise itself. The risk is still yours: a
platform can ask you to confirm your identity, limit the account or close it. X threatens permanent suspension.
[docs/PLATFORMS.md](docs/PLATFORMS.md) lists the risk and the limits of each platform. Start with an account you could lose.

This is version 0.1. The website drivers were built from public sources and tested against copies of the pages, **not yet
against live accounts**. Press **Rehearse** once for each post type: it does everything except the last click and shows
you a picture. Sites also change their pages, and then a driver needs an update. Castwerk stops and tells you, with a picture.

## Start

You need Docker or Podman, about 4 GB of free memory and 6 GB of disk space.

### Docker

```bash
git clone https://github.com/Crypto90/multi_story_post.git castwerk
```

```bash
cd castwerk && docker compose up -d
```

Open <http://localhost:8420> and choose a password.

### Podman

```bash
podman build -t castwerk .
```

```bash
mkdir -p ~/.config/containers/systemd && cp deploy/castwerk.container ~/.config/containers/systemd/
```

```bash
systemctl --user daemon-reload && systemctl --user start castwerk
```

`loginctl enable-linger` keeps it running when you are signed out.

## Your first post

1. **Accounts, Add account.** Choose a platform and press **Save and sign in**. A browser window opens. Sign in as usual, then press **Done**.
2. **New post.** Write, drop in files, choose accounts. The preview shows how each file will look, and problems are listed before you save.
3. Save it as a draft, open it in the planner and press **Rehearse**. Look at the picture.
4. If it looks right: **Post now**, a time, or **Add to queue**.

**Settings** has the time zone, posting slots per brand, notifications (Discord, ntfy or any address that takes a message) and a pause button for everything.

### Stories through a phone

Twitch and TikTok offer stories only in their apps. Castwerk can use an Android phone in your Wi-Fi or BlueStacks:
turn on wireless debugging (phone) or Android Debug Bridge (BlueStacks), then enter the address under **Settings, Android phone**.
For BlueStacks on the same computer it is `host.docker.internal:5555`. An account can have a phone of its own.

## Open it from other devices

By default only the computer that runs Castwerk can open it. Whoever can sign in there can use all your accounts, so think before you open it up,
and choose the password first: until then, anybody who can open the page can choose it.

* **Best: a private network such as Tailscale or WireGuard.** Install it on both devices. With `tailscale serve 8420` you also get HTTPS, then set `CASTWERK_HTTPS=1` in a file named `.env`.
* **At home:** put `CASTWERK_BIND=0.0.0.0` in a file named `.env` and run `docker compose up -d` again. Then open `http://<address of the computer>:8420`.
  Your password travels unencrypted through your network this way.
* **Behind a reverse proxy with HTTPS:** set `CASTWERK_HTTPS=1`. The proxy must pass WebSockets through, keep the `Host` header and add
  `X-Forwarded-For`. Make sure that Castwerk can only be reached through the proxy: with the proxy on the same computer, leave `CASTWERK_BIND` as it is.

Never forward the port in your router.

## Update and back up

```bash
git pull && docker compose up -d --build
```

Everything is in the volume `castwerk-data`: the database, your files and the signed-in browser profiles. Treat a backup like a password.

```bash
docker compose stop && docker run --rm -v castwerk-data:/data -v "$PWD":/backup ubuntu tar czf /backup/castwerk-backup.tar.gz /data && docker compose start
```

Forgot the password? Set `CASTWERK_PASSWORD` in the container, for example in `compose.yaml` under `environment`. This also signs out every device and deletes all API keys.

## For developers

FastAPI, SQLite, Playwright and ffmpeg in `server/`, React in `web/`. [docs/DRIVERS.md](docs/DRIVERS.md) explains how to add or repair a platform.

```bash
cd server && python3 -m venv .venv && .venv/bin/pip install -e ".[dev,instagram]" && .venv/bin/playwright install chromium && .venv/bin/pytest -n auto
```

```bash
cd web && npm ci && npm run build
```

When a site moves a button, you can repair it without a new version: put the new selector into `selectors.json` in the data directory.

The original scripts of this project are in [`legacy/`](legacy/), and [docs/AUDIT.md](docs/AUDIT.md) explains why they were replaced.

## License

[Apache-2.0](LICENSE). Notices of other projects are in [THIRD_PARTY.md](THIRD_PARTY.md). Castwerk is not connected to any of the platforms it posts to.
