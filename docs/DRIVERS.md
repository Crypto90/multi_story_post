# Writing a platform driver

A platform is one Python module in `server/castwerk/platforms/` plus one JSON file with its selectors in
`platforms/selectors/`. List the module in `platforms/__init__.py`, and it appears in the web interface.

Look at `x.py` (website) and `discord.py` (free token) first: every other driver follows them.

## The one rule that matters

Call `job.commit()` directly before the action that makes the post public, and nowhere earlier.

* Before `commit()`: raise `DriverError`. Nothing was sent, so Castwerk tries again later.
* After `commit()`: raise `Rejected` only for an answer that names a refusal, such as a duplicate or a limit. “Something
  went wrong”, a 5xx answer and silence leave it open. Raise `RuntimeError` with a sentence for the user: Castwerk then
  asks them to look and never tries again by itself.
* Return a `Result` only after a real confirmation: a good answer to the request that creates the post, a success message,
  or the address of the new post. An editor that closed is not one. Look for messages outside the text the user typed.
* `job.uncommit()` takes it back. Use it only when it is certain that nothing arrived, such as a refused connection.

`commit()` itself stops the driver in a rehearsal and in assist mode, so a driver needs no extra code for either.

The check-up on the accounts page rehearses every post type by itself. If a rehearsal leaves something on the platform, such as
the private draft that an upload to YouTube creates, say so in `leaves` of the post type: then it only runs when somebody starts it.

A setting that makes a post less public or labels it (who can see it, AI, NSFW, made for kids) must be set, or the driver
raises `PageChanged` before `commit()`. A warning is not enough.

## What the editor checks

The editor should refuse what would fail later. A platform can say more than its limits: `measure` returns the length with
everything the driver adds to the text, such as the link, `problems` returns sentences about other mistakes, and `alt_text`
and `max_alt` of a post type tell which files take a description and how long it may be. Use the same functions in the
driver, so that both always agree. `left_out(text, link)` from `base.py` returns the link if the text does not hold it.
Use `length` from `_page.py` as `text_length` where the site counts like JavaScript, which is almost everywhere.

**Polls.** Call the post type `poll` and give it the option `answers_of(most, length)` from `base.py`. The text of the post is
the question, `answers(job.options)` returns the answers as a list, and the editor asks for them only once per post.

**Files.** `MediaRule` says what a post type takes, and the files in `job.files` already have that shape. `alike=True` gives all
of them the shape of the first one, `kinds=("image", "document")` also takes a PDF, and with `bind=True` several pictures
arrive as one PDF. `slack=0` refuses a video that is only a little too long, for sites that cut the rest off without a word.

## Errors

| Raise | When | What happens |
|---|---|---|
| `DriverError` | temporary problem, nothing sent | up to 4 tries |
| `NeedsLogin` | signed out, token revoked | account is marked, user is notified |
| `NeedsHuman` | captcha, security question | same, with a link to the live window |
| `PageChanged` | a button is missing | failed, with a screenshot |
| `Rejected` | the platform refused the post | failed, with its message |

## Website drivers

`async with tab(job, url) as web:` opens the page in the browser of the account and adds a screenshot to every
error. `web` finds things by name in the selector file: `click`, `click_if`, `fill`, `upload`, `find`, `seen`,
`gone`, `enabled`, `first_of`, `locate`. An entry is one selector or a list of alternatives in Playwright syntax.
`{name}` in a selector is replaced by a keyword argument. Prefer `data-testid`, ids and roles over classes and texts.
Where a text is unavoidable, list the English and the German one. `signed_out_url` is a regular expression.

Wait for uploads as long as `job.patience`, which grows with the size of the files. When one of several files fails, most
sites go on without it, so name the messages about files as the third argument: `enabled("send", job.patience,
"upload_error")` then stops the post. Add files before a link is typed if the preview of the link could pass for a file.
`fill` stops when the editor cuts the text off or still holds something else.

Type only into the composer. Other fields on the page look the same: a comment in the feed, or an open private conversation,
where Enter sends the text. Start the selector for the text at the window of the composer. Read back what can get lost: the
answers of a poll, the pages of a document, the name of the Page that posts. Say in a comment when a selector is a guess.

Do not hide the automation and do not solve captchas. Raise `NeedsHuman`.

`_page.py` has what most of these drivers need after the click: `listen` collects the answers of the server, `messages`
reads what the page says without the words of the user, and `REFUSED` tells a named refusal from a vague error. Run the
text through `close_lists` before typing it: a hashtag or name at the end leaves a list open that covers the button.

## Tests

`tests/conftest.py` serves replica pages from `tests/replicas/` under the real addresses. A replica proves that the
driver does the right steps in the right order. It does not prove that the live site still looks the same: use
**Rehearse** in the web interface for that.
