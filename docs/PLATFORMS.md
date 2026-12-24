# Platforms: what works, how, and at what risk

As of December 2026. Rules change often, so check the terms of a platform before you rely on this page.

**How much has been tested:** every driver passes its tests against copies of the pages or a stand-in for the interface.
None has posted to a live account yet. “Evidence” says how well the steps are documented elsewhere. Use **Rehearse** once per post type.

| Platform | Route | Risk | Evidence |
|---|---|---|---|
| Discord | webhook, official and free | low | official documentation |
| Telegram | bot, official and free | low | official documentation |
| Bluesky | app password, official and free | low | official documentation |
| Mastodon | access token, official and free | low | official documentation |
| YouTube | YouTube Studio in the browser | medium | other open projects use the same steps |
| TikTok video, photos | TikTok Studio in the browser | medium | video: other open projects; photos: disputed |
| Instagram post, carousel, reel | website | medium | other open projects use the same steps |
| Instagram story, highlight | private interface of the app (instagrapi) with your browser session | medium to high | library checked, sign-in untested |
| Facebook | website | medium | profile: other open projects; Page: own knowledge; story: other open projects and Facebook's own page |
| Threads | website | medium | start page documented by Meta, rest partly own knowledge |
| Pinterest | website | medium | another open project |
| LinkedIn | website | medium | profile: other open projects; company page: own knowledge |
| Ko-fi | website | medium | another open project, described as tested |
| Snapchat | website | medium | mostly own knowledge |
| Reddit | website | medium | weak, many steps from own knowledge |
| X | website | high | a redesigned editor is being rolled out |
| Twitch, TikTok story | app on a phone | medium | button names are guesses, positions from the original scripts |

## Things worth knowing

**X.** The rules forbid automating the website and name permanent suspension. The official interface has no free tier any
more: a post costs $0.015, with a link $0.20. That is why Castwerk fills in the post and you press the button.

**Reddit.** The free official interface accepts no new applications since the end of October 2026 and ends in March 2027.
Reddit asks accounts that look automated to prove that a human is behind them. Many communities forbid advertising.

**Instagram.** Meta also has a free official interface. It needs your own Meta app, a professional account and a public
address for your files, and it offers neither highlights nor link stickers. Castwerk does not need any of that.
Since December 2025 a post or reel takes 5 hashtags instead of 30, so Castwerk stops at 5.

**YouTube.** The official interface is free too, but needs your own Google project. Castwerk works without it. Links in
descriptions of Shorts are not clickable, and videos above 15 minutes need a channel with a confirmed phone number.

**TikTok.** The official posting interface rejects tools for personal use, so its Studio page is the free way.

**Twitch.** In October 2026 Twitch moved clips into “Stream Recaps”. Reports differ on what is left of stories. If your
app no longer offers them, this post type cannot work, for the original scripts just as little as for Castwerk.

**LinkedIn.** A document is one PDF of up to 100 MB and 300 pages, or up to 20 pictures that become its pages. Everyone who sees the post can
download it. LinkedIn is moving accounts to a new editor, and Castwerk knows both. Rehearse documents and polls once, above all on a company
page: nobody has described them there. If the audience is preset to your connections only, Castwerk warns you.

**Facebook.** A story is one photo, or one video of 3 to 60 seconds, without text and link: draw the text onto the picture first. The people
who see it are the ones you chose last for stories. Facebook decides for each account whether its website takes videos as a story. The label
for AI is only found when Facebook is set to English or German.

**Ko-fi.** There is no interface for posts, and the terms bar automatic use. Your income runs through this account, so
leave it on “I press the button”. An image post takes up to 8 pictures.

**Discord.** 20 MB per file on a server without boosts. **Telegram.** 50 MB per file.

## Polls

You type the answers once, and every poll of a post uses them. The text is the question.

| Platform | Answers | Open for | Files |
|---|---|---|---|
| Telegram | up to 12, 100 characters each | up to 30 days, or without an end | a picture or a video |
| Discord | up to 10, 55 characters each | up to 32 days | none |
| Mastodon | 4, 50 characters each, unless your server allows more | up to 1 week | only on servers with Mastodon 4.6 or newer |
| X | 2 to 4, 25 characters each | up to 7 days | none |
| Threads | 2 to 4, 25 characters each | 24 hours | none |
| LinkedIn | 2 to 4, 30 characters each | 1 day to 2 weeks | none |
| YouTube | 2 to 4, 65 characters each | without an end | none |
| Instagram story | 2 to 4, as a sticker with a question of its own | as long as the story | the story itself |

* **X** is replacing its editor. Where it shows no boxes for the length, Castwerk can only post polls of 1 day by itself. For another length
  choose “I press the button” and set it by hand. A poll cannot be changed afterwards.
* **LinkedIn.** The poll has a field for its question. If you leave it empty, the text is the question. LinkedIn allows no polls about
  political opinions, medical information or other sensitive data.
* **YouTube.** According to its own help pages, posts and polls are currently not available in Germany. Whether that is still so is not
  certain: a rehearsal shows if your channel has the editor.
* **Instagram.** Look at your first story with a poll in the app. How the sticker looks is untested, and so are three or four answers, a poll
  on a video, and a poll together with a link.

## What is not there

* **Pinterest carousels.** The page for new Pins makes a Pin of its own out of every picture. An older page may still offer
  “Create carousel” to business accounts, but nobody has described what comes after that button, so there is nothing to build on yet.
* **Polls on Reddit.** Reddit took them off its website in March 2025, and nothing says that they are back. They are only known to work in its app.
* **Polls on Facebook.** Facebook normally offers none for posts on a profile or a Page. **Bluesky** has no polls yet, but is working on them.
* Comments, messages and statistics. Castwerk only posts.
* Kick, Patreon, WhatsApp channels and Steam: they offer no way to post, or only one with a high risk for the account.

## Keeping an account healthy

Every account has a limit per day and a pause between two posts, and Castwerk keeps to them. You can change both in the
settings of the account. Sign in from the network Castwerk runs in, use an account that has existed for a while, and do
not send the same text everywhere in the same minute.
