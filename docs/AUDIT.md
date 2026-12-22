# Audit of Multi Story Post 1.0.1

State: December 2026, repository at commit `e70b280`. The old files are unchanged in [`legacy/`](../legacy).
Nothing was run against a real account. The Instagram part was checked by running the original `main()` with the
network calls replaced, against instagrapi 2.2.1 (the version of July 2025) and 3.2.26 (current).

## Result

The idea works, but the scripts cannot be made reliable step by step. Two of three depend on fixed screen positions
and never notice a failure, and the third one breaks after it has already posted. Castwerk is a rewrite.

## What was wrong

| # | Weight | Where | Finding |
|---|---|---|---|
| 1 | High | `upload_instagram.py:22` | `highlight_user_feed` does not exist in instagrapi, neither in 2.2.1 nor in 3.2.26. The script stops with an `AttributeError` **after** the story is online. The highlight never worked, and running the script again posts the story twice. |
| 2 | High | `upload_instagram.py:31,39` | Even with that fixed, `highlight_edit(media=…, cover=…)` and `highlight_create(media=…)` use parameters that do not exist. |
| 3 | High | `upload_instagram.py:5-6` | The password is typed into the source file, and there is no `.gitignore`. One careless commit publishes it. |
| 4 | High | `upload_instagram.py:10-13` | Every run signs in from scratch as a new device, without a stored session and without a second factor. That is what makes Instagram ask for codes or lock accounts. |
| 5 | High | `upload_tiktok.py`, `upload_twitch.py` | Fixed taps such as `tap(975, 1885)` after fixed waits. A different resolution, language, app version, popup or slow start makes them press something else. |
| 6 | High | both, `adb()` | `capture_output=True` hides every error and no return code is checked. The scripts print “✅ Done” even when BlueStacks is not running. |
| 7 | Medium | both | “First picture in the gallery” is assumed to be the new one. If the scan is late, an older private picture goes online. |
| 8 | Medium | `*.bat` | “All scripts completed” appears regardless of errors, and the combined script carries on after a failure. |
| 9 | Medium | both | `shell=True` with unquoted paths: a file name with a space breaks the command, other characters could run commands. |
| 10 | Medium | repository | `adb.exe`, `fastboot.exe` and DLLs are committed without version or licence. `fastboot.exe` is never used. |
| 11 | Low | `upload_tiktok.py:28,72` | Copied from the Twitch script: `launch_twitch()` starts TikTok, and the last line tells you to check Twitch. |
| 12 | Low | both | The device address is fixed, `user_rotation` has no effect while auto-rotate is on, the media scan broadcast is deprecated, `swipe` and two imports are unused. |
| 13 | Low | `README.md`, `README.txt` | The text says the highlight has to exist, the code tries to create it. Two copies of the same text, Windows only. |

No passwords or keys were found in the files or in the history. The download 1.0.1 holds the same programs as the
repository.

## What was missing

Videos, more than one account, any platform besides three stories, scheduling, a way to see what happened, retries
that cannot post twice, and a way to run it without Windows and an open desktop.

## Twitch changed

On 20 October 2026 Twitch moved clips from Stories into the new “Stream Recaps”. Reports differ on what is left of
photo and video stories in the app, so the button that the old script presses may no longer exist. Castwerk keeps a
Twitch story type that hands the file to the app on your phone, and it always leaves the last step to you unless you
change that.

## What Castwerk does instead

| Old problem | Now |
|---|---|
| Password in a file | You sign in yourself in a live browser window. Castwerk keeps the session, not the password. |
| New device on every run | One lasting browser profile per account |
| Fixed taps | Real websites with named buttons. On the phone, buttons are found by name first. |
| “Done” without checking | Every post has a status, a log and a screenshot |
| Posting twice | After the last click nothing is ever repeated by itself. If the result is unclear, Castwerk asks you. |
| Pictures only | Pictures and videos, converted to what each post type accepts |
| Run it by hand | Calendar, queue, repeating posts |
| Windows and BlueStacks | One container for Docker or Podman |

## Name

“Multi Story Post” describes one post type and is hard to search for. The proposal is **Castwerk**: *cast* as in
broadcast, *Werk* as in workshop. In December 2026 the name was free on GitHub, PyPI, npm and Docker Hub. That is not a
trademark search. Two alternatives were also free: Larkpost and Omnicrier.
