# Posting with scripts

Everything the web interface does with posts is also available to your own programs: a stream bot, a cron job,
OBS, n8n, Home Assistant or Stream Deck.

1. Open **Settings, API keys for scripts**, and create a key. It is shown once.
2. Send it with every request: `Authorization: Bearer cwk_…`

A key can upload files, plan, change and delete posts, and read their status. It cannot add accounts, open their
browser windows, or change settings and the password. What belongs to an account alone, such as the Facebook Page it
posts to, stays as you set it: a post cannot replace it. Delete a key in the settings and it stops working at once.
If Castwerk runs on another computer, use HTTPS (see the README): over plain HTTP anyone in between can read the key.

## The quickest way

[`examples/post.py`](../examples/post.py) needs nothing but Python:

```bash
export CASTWERK_KEY=cwk_your_key
```

```bash
python examples/post.py --list
```

```bash
python examples/post.py --to 3:story --to 5:short --file clip.mp4 --text "Live now!" --wait
```

Add options with `--option NAME=VALUE`. A value is a text, a switch takes `true` or `false`, and `media` and `alt` take JSON.
For a poll, repeat the option for each answer:

```bash
python examples/post.py --to 7:poll --text "Stream on Friday?" --option answers=Yes --option answers=No
```

## With curl

Upload a file. The body is the file itself, and the answer contains its `id`:

```bash
curl -H "Authorization: Bearer $CASTWERK_KEY" --data-binary @clip.mp4 -H "Content-Type: application/octet-stream" "http://localhost:8420/api/media?name=clip.mp4"
```

Post it now to two accounts:

```bash
curl http://localhost:8420/api/posts \
  -H "Authorization: Bearer $CASTWERK_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: stream-2027-01-15" \
  -d '{
    "text": "Live now!",
    "media": [12],
    "action": "now",
    "targets": [
      {"account_id": 3, "post_type": "story"},
      {"account_id": 5, "post_type": "short", "options": {"title": "Best moment today"}}
    ]
  }'
```

See how it went:

```bash
curl -H "Authorization: Bearer $CASTWERK_KEY" http://localhost:8420/api/posts/42
```

## When your stream starts

A post with `"action": "live"` waits until your stream starts. Castwerk notices that through Twitch or OBS, or your own program says it:

```bash
curl http://localhost:8420/api/live -H "Authorization: Bearer $CASTWERK_KEY" -H "Content-Type: application/json" \
  -d '{"state": "started", "title": "Winter special", "game": "Celeste", "link": "https://www.twitch.tv/your_channel"}'
```

`state` is `started` or `stopped`. `at` is optional: when that happened, in seconds since 1970, if your message may arrive late.
The answer `{"new": false}` means that this start belongs to a stream that Castwerk knows already. While Twitch is connected, a start
only counts once Twitch shows it too, unless you switch that off in the settings.

`{title}`, `{game}`, `{channel}` and `{link}` in the text, the title, the link and the options are filled in then. What nobody knows
stays empty, and a long title is cut where the text would not fit otherwise.

## Fields of a post

| Field | Meaning |
|---|---|
| `targets` | One entry per account and post type. `GET /api/accounts` and `GET /api/platforms` list what exists. |
| `targets[].options` | Options of the post type, for example `subreddit` for Reddit; `python examples/post.py --list` shows them. Also `text`, `title`, `link` and `media` to use something else for this account (`"media": []` = no files here), `fit` (`auto`, `blur`, `crop`, `none`), `alt` (`{"12": "A cat"}`) and `mode` (`auto`, `assist`). A poll has its `answers` here (`["Yes", "No"]`), and `text` is the question. |
| `action` | `now`, `schedule` (needs `scheduled_at`), `queue` (next free posting time), `live` (when your stream starts) or `draft` (default) |
| `on_live` | For `live`: `always` (default) or `once`, only the next stream |
| `scheduled_at` | `2027-01-15T18:00` is your local time as set in Castwerk. `2027-01-15T17:00Z` is UTC. |
| `repeat`, `repeat_until` | `daily`, `weekdays`, `weekly`, `biweekly`, `monthly` |
| `text`, `title`, `link`, `media` | Shared by all targets. `media` holds the ids of uploaded files. |

**Never post twice:** send an `Idempotency-Key` of your choice with `POST /api/posts`. If your script loses the
answer and sends the request again with the same key, it gets the first post back instead of a second one.
`examples/post.py` does that by itself. When it gives up, it prints the key, and `--key` sends the same post again.

## Status

Each entry in `targets` has its own `status`, and `state` of the post sums them up, worst first. A post whose targets
are all still `queued` is `scheduled`, and one that waits for your stream is `live`, with targets that are `draft`. While a target waits for a pause or a limit of its account, `hint` says so.

| Status | Meaning |
|---|---|
| `draft`, `queued`, `running` | not sent yet, planned, being sent |
| `done` | online, with its address in `url` where the platform shows one. Phone apps confirm nothing: there it means that the button was pressed and is gone. |
| `waiting` | needs you: the account uses “I press the button”, or `mode` is `assist` |
| `failed` | not online, the reason is in `error` |
| `uncertain` | sent, but the platform did not confirm it. Look before you try again. |
| `missed`, `cancelled` | too late, or skipped by you |

X, Reddit, Ko-fi, LinkedIn, Snapchat and stories through a phone wait for you by default. `"mode": "auto"` changes
that for one post, the account settings change it for good. Read the risk note of the platform first.

## All addresses

| | |
|---|---|
| `GET /api/platforms`, `/api/brands`, `/api/accounts` | what you can post, and where |
| `GET /api/media?limit=…&before=…`, `?ids=1,2`, `POST /api/media?name=…`, `DELETE /api/media/{id}` | files, the newest first, up to 500 at a time. `before` is the last `id` you have. |
| `POST /api/check` | same body as a post: lists problems without saving anything |
| `POST /api/live` | your stream has started or stopped, see above. The key inside the script for OBS can do this and nothing else. |
| `GET /api/posts?start=…&end=…&status=…`, `POST /api/posts` | list, create. `status` is one `state`, times are written like `scheduled_at`. The list holds every post that is not over yet and the last 500 that are, or the newest ones up to a `limit` of your choice. |
| `GET`, `PUT`, `DELETE /api/posts/{id}` | one post. With `"base"`, the `updated_at` you know, `PUT` answers `409` instead of replacing a newer version. |
| `POST /api/posts/{id}/move`, `/duplicate` | new time (`{"scheduled_at": …}`, not for a post that waits for your stream), copy as a draft |
| `GET /api/targets/{id}/log` | what happened, step by step |
| `POST /api/targets/{id}/retry`, `/cancel`, `/rehearse`, `/assist` | same as the buttons |
| `POST /api/targets/{id}/confirm` | `{"posted": true, "url": "…"}` after you looked yourself |

Errors come as `{"detail": "…"}` with a sentence you can show. `401` means the key is wrong, `403` that a key may
not do this, `422` that something in the post does not fit, `413` that a request or file is too large.
