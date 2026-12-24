#!/usr/bin/env python3
"""Post from the command line through the API of Castwerk. Needs only Python 3.10 or newer.

  export CASTWERK_KEY=cwk_...            # Settings, API keys for scripts
  python post.py --list                  # accounts and their post types
  python post.py --to 3:story --to 5:short --file clip.mp4 --text "Live now!"
  python post.py --to 3:reel --file clip.mp4 --at "2027-01-15 18:00" --option share_to_feed=true
  python post.py --to 7:poll --text "Stream on Friday?" --option answers=Yes --option answers=No
"""

import argparse
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

URL = os.environ.get("CASTWERK_URL", "http://localhost:8420").rstrip("/")


class Lost(Exception):
    """No answer: the server may have done it or not."""


def call(method, path, body=None, file=None, headers=None):
    data = file or (None if body is None else json.dumps(body).encode())
    headers = {"Authorization": f"Bearer {os.environ.get('CASTWERK_KEY', '')}", **(headers or {})}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if file:
        headers["Content-Length"] = str(os.fstat(file.fileno()).st_size)
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{URL}/api{path}", data, headers, method=method)) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        if error.code in (502, 503, 504):  # a proxy that got no answer itself
            raise Lost(f"{error.code} {error.reason}") from error
        try:
            detail = json.load(error)["detail"]
        except (ValueError, KeyError):
            detail = error.reason
        sys.exit(f"{error.code}: {detail}")
    except urllib.error.URLError as error:
        if file and isinstance(error.reason, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            sys.exit(f"Castwerk ended the upload of {file.name}. It may be too large, or not a file that Castwerk knows.")
        raise Lost(error.reason) from error
    except (OSError, http.client.HTTPException) as error:
        raise Lost(error) from error


def create(body, key):
    """Sending it again with the same key never makes a second post."""
    for pause in (1, 3, 6, 0):
        try:
            return call("POST", "/posts", body, headers={"Idempotency-Key": key})
        except Lost as error:
            lost = error
            time.sleep(pause)
    sys.exit(f"No answer from Castwerk ({lost}). The post may have been made. Look there first, or run the same command again with --key {key}")


COMMON = ("text", "title", "link", "fit", "mode")  # every post type has these, on top of its own options


def read_options(pairs, kinds):
    """Turn NAME=VALUE into the options of each post type. Everything is a text, so a title may be 2048. Only a switch is true or false."""
    found = [{} for _ in kinds]
    for pair in pairs:
        name, _, text = pair.partition("=")
        known = False
        for options, kind in zip(found, kinds):
            option = next((option for option in kind["options"] if option["key"] == name), None)
            if option and option["kind"] == "switch":
                if text.lower() not in ("true", "false"):
                    sys.exit(f"--option {name} is a switch, use {name}=true or {name}=false")
                options[name] = text.lower() == "true"
            elif option and option["kind"] == "answers":  # one --option for each answer of a poll
                options.setdefault(name, []).append(text)
            elif option or name in COMMON:
                options[name] = text
            elif name in ("media", "alt"):  # a list of file numbers, or a description for each of them
                try:
                    options[name] = json.loads(text)
                except ValueError:
                    sys.exit(f"--option {name} has to be JSON, see docs/API.md")
            else:
                continue
            known = True
        if not known:
            sys.exit(f"there is no option {name} here, --list shows all of them")
    return found


def main():
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--list", action="store_true", help="show accounts, post types and their options")
    ask.add_argument("--to", action="append", default=[], metavar="ACCOUNT:TYPE", help="where to post, can be repeated")
    ask.add_argument("--text", default="")
    ask.add_argument("--title", default="")
    ask.add_argument("--link", default="")
    ask.add_argument("--file", action="append", default=[], help="image, video or PDF, can be repeated")
    ask.add_argument("--option", action="append", default=[], metavar="NAME=VALUE", help="an option of the post type")
    when = ask.add_mutually_exclusive_group()
    when.add_argument("--at", help='your local time, for example "2027-01-15 18:00"')
    when.add_argument("--queue", action="store_true", help="use the next free posting time")
    ask.add_argument("--draft", action="store_true")
    ask.add_argument("--wait", action="store_true", help="wait until the post is through")
    ask.add_argument("--key", default="", help="send a post again whose answer was lost, without posting twice")
    args = ask.parse_args()
    if not args.to and not args.list:
        ask.error("choose at least one account with --to, or use --list")

    # Small requests first: with a wrong key, the server would stop a large upload in the middle and nobody would see why.
    platforms = {platform["key"]: platform for platform in call("GET", "/platforms")}
    accounts = call("GET", "/accounts")
    platform_of = {str(account["id"]): platforms[account["platform"]] for account in accounts}
    if args.list:
        for account in accounts:
            print(f"{account['id']:>4}  {platforms[account['platform']]['name']}: {account['label']} ({account['status']})")
            for kind in platforms[account["platform"]]["types"]:
                options = ", ".join(option["key"] + ("*" if option["required"] else "") for option in kind["options"])
                print(f"        --to {account['id']}:{kind['key']:<12} {options}")
        return

    kinds = []
    for to in args.to:
        account, _, name = to.partition(":")
        kind = next((kind for kind in platform_of.get(account, {"types": []})["types"] if kind["key"] == name), None)
        if not kind:
            sys.exit(f"--to {to} does not exist, --list shows all accounts and post types")
        kinds.append(kind)
    options = read_options(args.option, kinds)
    media = []
    for name in args.file:
        with open(name, "rb") as file:
            media.append(call("POST", f"/media?name={urllib.parse.quote(Path(name).name)}", file=file)["id"])
    targets = [{"account_id": int(to.partition(":")[0]), "post_type": kind["key"], "options": more} for to, kind, more in zip(args.to, kinds, options)]
    post = create(
        {
            "text": args.text, "title": args.title, "link": args.link, "media": media, "targets": targets, "scheduled_at": args.at,
            "action": "draft" if args.draft else "queue" if args.queue else "schedule" if args.at else "now",
        },
        args.key or str(uuid.uuid4()),
    )
    print(f"Post {post['id']}: {post['state']}, {post['scheduled_at'] or 'no time'}")
    while args.wait and post["state"] in ("scheduled", "running"):
        time.sleep(3)
        post = call("GET", f"/posts/{post['id']}")
    if args.wait:
        for target in post["targets"]:
            print(f"  {target['account_id']}:{target['post_type']}  {target['status']}  {target['url'] or target['error'] or target['hint']}")
        sys.exit(any(target["status"] in ("failed", "uncertain", "missed") for target in post["targets"]))


if __name__ == "__main__":
    try:
        main()
    except Lost as error:
        sys.exit(f"Castwerk cannot be reached at {URL}: {error}")
