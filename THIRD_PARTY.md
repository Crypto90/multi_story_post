# Notices of other projects

Castwerk is licensed under Apache-2.0. It uses or learned from the projects below.

## Part of the web interface

| Project | License | Source |
|---|---|---|
| React, © Meta Platforms, Inc. and affiliates | MIT | https://github.com/facebook/react |
| noVNC 1.7, © The noVNC authors | MPL-2.0, unchanged | https://github.com/novnc/noVNC |
| Simple Icons | CC0-1.0. The logos are trademarks of their owners. | https://github.com/simple-icons/simple-icons |
| Bricolage Grotesque, © 2022 The Bricolage Grotesque Project Authors | OFL-1.1 | https://github.com/ateliertriay/bricolage |
| Schibsted Grotesk, © 2023 The Schibsted-Grotesk Project Authors | OFL-1.1 | https://github.com/schibsted/schibsted-grotesk |

## Part of the container

The container installs unchanged packages under their own licenses. The Python packages and their exact versions are in
`server/requirements.txt`. The system packages come from Ubuntu, with their licenses in `/usr/share/doc` inside the
container. Among them are ffmpeg (GPL), TigerVNC (GPL), Openbox (GPL), and Chromium (BSD and others) from the image of Playwright (Apache-2.0).

`deploy/seccomp-chromium.json` is the default profile of Moby (Apache-2.0, https://github.com/moby/moby) with one rule added for the sandbox of Chromium.

pypdfium2 (Apache-2.0 or BSD-3-Clause, https://github.com/pypdfium2-team/pypdfium2) contains PDFium (BSD-3-Clause and Apache-2.0) and the
libraries it is built from. Their licenses are next to it in the container.

## Knowledge about websites

The order of steps and the names of buttons on some websites were learned from these projects:

* awesome-agent-skills, © 2026 Khasky, MIT, https://github.com/khasky/awesome-agent-skills
* social-auto-upload, © 2023 dreammis, MIT, https://github.com/dreammis/social-auto-upload
* crossposter, © 2026 Apoorv Darshan, MIT, https://github.com/apoorvdarshan/crossposter
* vespera, © 2026 Vespera Contributors, MIT, https://github.com/JhinxDev/vespera
* reddit-bot, © 2023 Mark Melnic, MIT, https://github.com/markmelnic/reddit-bot
* opencli, Apache-2.0, https://github.com/jackwener/opencli
* agent-skills, MIT, https://github.com/khasky/agent-skills
* last-one-click, MIT, https://github.com/shibuhachi-works/last-one-click
* axi-any-website, MIT, https://github.com/arda-tuz/axi-any-website
* x-rest-api, MIT, https://github.com/KilimcininKorOglu/x-rest-api
* xrs, MIT, https://github.com/TheGreatSageEqualToHeaven/xrs
* Astra-Deck, MIT, https://github.com/SysAdminDoc/Astra-Deck
* bycoda, MIT, https://github.com/bahadryalcn/bycoda
* automatedLinkedIn, MIT, https://github.com/dharmendrashah/automatedLinkedIn
* AI-Driven-LinkedIn-Post-Engine, MIT, https://github.com/amansharma2005/AI-Driven-LinkedIn-Post-Engine
* linkedin_engagement_manager, MIT, https://github.com/christopherqueenconsulting/linkedin_engagement_manager
* skills, MIT, https://github.com/HT-Moh/skills and https://github.com/amigoscode/skills
* capture, MIT, https://github.com/crouton-labs/capture
* hackathon-auto-archiver, MIT, https://github.com/djhmateer/hackathon-auto-archiver
* PostyBirb, BSD-3-Clause, https://github.com/mvdicarlo/postybirb
* Danbooru, BSD-2-Clause, https://github.com/danbooru/danbooru

### MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
