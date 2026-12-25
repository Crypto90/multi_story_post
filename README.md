# Castwerk

Your own broadcasting station for social media. Write a post once, choose accounts, pick a time. Castwerk runs at home
in one container, posts to 16 platforms by itself, and costs nothing: no subscription, no paid API, no account limit.

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/K3K314GUP)

![The planner of Castwerk](docs/images/planner.png)

* **Stories, reels, Shorts, wide videos, carousels, threads, polls, documents, Pins, link posts.** Images and videos, wherever a platform takes them.
* **Calendar and queue.** Fixed times, posting slots per brand, repeats, drafts, drag and drop.
* **“I am live” by itself.** Prepare a post once, and it goes out whenever your stream starts, with its title, game and link.
* **Pictures with text.** Make your weekly stream plan, “I am live” or an announcement as a story, in six looks and the colour of your brand.
* **Several accounts of every platform,** grouped into brands. Each account has its own separate browser, so they never mix.
* **One file fits everywhere.** Castwerk crops, adds borders, converts and shrinks per platform, also photos (HEIC) and HDR videos of an iPhone. It removes GPS position and phone model.
* **You sign in yourself,** in a real browser window inside the web interface, with your second factor. Castwerk never sees your password.
* **Never twice.** If it is unclear whether a post went out, Castwerk asks you and does not try again by itself.
* **Check-up.** One button tries out all your accounts without publishing anything, also once a week by itself.
* **An API for your scripts,** with keys you can revoke: [docs/API.md](docs/API.md).
* **Works on the phone,** in light and dark, in English and German.

| Write once, see every version | Make this week's stream plan | Accounts and check-up | On the phone |
|---|---|---|---|
| ![Writing a post](docs/images/composer.png) | ![The picture editor with a stream plan](docs/images/editor.png) | ![Accounts in dark mode](docs/images/accounts-dark.png) | ![The planner on a phone](docs/images/phone.png) |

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

**You press the button** means: at the planned time Castwerk tells you. One click opens the page and fills in everything, you look,
press the button in the live window, done. You can switch every account to automatic and back.

### Read this first

Most platforms offer no free way for programs to post, and their terms forbid automating the website. Castwerk works
with your own browser and your own account, at a human pace, and does not disguise itself. The risk is still yours: a
platform can ask you to confirm your identity, limit the account or close it. X threatens permanent suspension.
[docs/PLATFORMS.md](docs/PLATFORMS.md) lists the risk and the limits of each platform. Start with an account you could lose.

This is version 0.1. The website drivers were built from public sources and tested against copies of the pages, **not yet
against live accounts**. Press **Rehearse** once for each post type: it does everything except the last click. For a
website you also find a picture of the page under **Show log**. Sites also change their pages, and then a driver needs an update. Castwerk stops and tells you, with a picture.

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

1. **Accounts, Add account.** Choose a platform and press **Save and sign in**. A browser window opens. Sign in as usual, then press **Done, close the window**.
2. **New post.** Write, drop in files, choose accounts. The preview shows how each file will look, and problems are listed before you save.
3. Save it as a draft, open it in the planner and press **Rehearse**. For websites, **Show log** has a picture of the filled-in page.
4. If it looks right: **Post now**, a time, or **Add to the queue**.

**Settings** has the time zone, posting slots per brand, notifications (Discord, ntfy or any address that takes a message) and a pause button for everything.

### Pictures with text

Stories take no text, so the text has to be on the picture. **Media, Make a picture** has templates for a stream plan, “live now”, an announcement
and a photo with a caption, as story, portrait, square or wide picture. The text gets smaller by itself when it is long, stays away from the buttons
of the apps, and the colours follow the one of your brand.

Next week's plan takes a minute: open last week's picture under **Media**, press **Change the picture**, then **Next week**, and change the games.

### Check-up

Websites change. The check-up shows it before your next post does. Under **Accounts**, press **Check everything**: Castwerk fills in the post types of your
connected accounts with a small sample and stops before the last click. Click on a result to see the reason and a picture of the page.
Choose **Every week**, and it runs by itself and sends you a message when something is wrong.

* Your posts always go first. While Castwerk is paused, the weekly check waits too.
* Some post types are left out and start with a click of their own: videos and Shorts on YouTube, Pins and blog posts on Ko-fi, because even a rehearsal
  leaves a draft there, and stories through a phone, because they take over its screen.
* An account in which a post waits for you is not checked until you have finished it.
* Reddit needs a community and Pinterest a board. Castwerk takes them from your newest post there, a draft is enough.

### Posts that go out when your stream starts

Write a post and choose **When I go live**, for every stream or only for the next one. Buttons insert the title, the game and the link of the stream.
Castwerk learns about the start in one of two ways, both under **Settings, Going live**:

* **OBS:** download the script, then in OBS open **Tools, Scripts**, press the plus sign and choose the file. This works for every platform and needs no account.
  If OBS runs on another computer than Castwerk, open Castwerk by its address in your network first (see below) and download the script there: the address is written into it.
  The script holds a key that can report your stream and nothing else.
* **Twitch:** free and official, and the only way to fill in title and game. Twitch wants every program to have an ID, and Castwerk shows how to get one in about five minutes.

With both, a start in OBS counts once Twitch shows it too, so a test in OBS stays without consequences. There is a switch for people who also stream to other platforms.

* Nothing goes out twice for one evening: a stream that breaks off and comes back is the same one, and so is any start within the next four hours. Both times can be changed.
* Nothing goes out for a stream that is over: a short test, a computer that was off, or an account whose limit is reached ends with a note and not with a late post.
* **Send now** in the planner sends the waiting posts by hand.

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

**Settings, Backup** makes one file with everything: accounts with their sign-ins, posts, settings, pictures and videos. Without the pictures and
videos it is small. The file is always encrypted with the password of the web interface, because whoever can open it can use all your accounts.

* A file keeps its password. If you change yours later, older files still need the old one, and without it nobody can open them.
* Castwerk needs a quiet moment for it: no post is being published and no browser window is open.
* API keys, the script for OBS, screenshots and the pairing with an Android phone are not in the file. After restoring, the old keys and the old script do not work any more, so make new ones.

**To restore,** choose **I have a backup** on the first page of a new installation, or **Settings, Backup, Choose a backup** in one that you use already.
Castwerk checks the whole file before it changes anything, and until then you can stop at any time. Then it restarts, and you sign in with the password of the backup.

* **Switch off the old installation for good.** If two of them run with the same accounts, every planned post goes out twice.
* After restoring, Castwerk is paused. Posts whose time has passed are marked as missed, because they may be online already. Look through the planner, then end the pause.
* It was the wrong backup? **Settings, Backup, Bring back the kept state** brings back what was there before, and keeps the other one in its place. Castwerk keeps it until the next restore or until you delete it there, in the folder `before-restore` of the volume `castwerk-data`.

If you set `CASTWERK_PASSWORD` in the container, that password still counts after restoring.

In an emergency, you can open a backup by hand. This makes a folder `opened` with everything in it, which can also be used as a data directory: Run it in a folder that belongs
to your normal user: the program in the container works as user 1000 and has to be allowed to write there.

```bash
docker compose run --rm --entrypoint /opt/venv/bin/python -v "$PWD":/backup castwerk -m castwerk.backup open /backup/castwerk-2027-01-04.castwerk /backup/opened
```

Forgot the password? Set `CASTWERK_PASSWORD` in the container, for example in `compose.yaml` under `environment`. Take one with at least 10 characters, or Castwerk makes no backups with it. This also signs out every device and deletes all API keys.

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
