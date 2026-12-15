# Watching a public webcam

Open-Span-03 can watch a live public webcam: paste its link as the address of a network stream.
It then asks it questions like any camera. Nothing is recorded from it unless you set that up
like for any stream.

## Add one

1. Either open the Webcams page (the starter list below; each card has **Watch this**), or
   open the Monitors page, choose **Add camera** and paste the link into "Camera address or
   link". Through the API: a stream of kind `http` (or `rtsp` for an `rtsp://` address) with
   the link as `uri`.
2. The link is checked first (`POST /streams/resolve-check`): what kind of link it is, the
   title, whether it is live, the picture size, or the reason it cannot be used.
3. Add questions and turn the monitor on (the starter list's cards do both for you).

What you can paste:

| Link | What happens |
|---|---|
| a direct stream: `rtsp://...`, an HLS playlist (`.m3u8`, or one a server announces as HLS), an MJPEG feed | opened as it is (`link_kind: direct`) |
| a YouTube Live link (`youtube.com/watch?v=...`, `/live/...`, a channel's `/live`) | looked up by the optional resolver (yt-dlp) into the live HLS address (`link_kind: resolved`) |
| a page of another site yt-dlp has an extractor for | the same |
| any other web page | `unsupported_link`: pages are not searched for video |

The video address a page leads to expires after a few hours; Open-Span-03 looks the page up
again by itself before reconnecting. Only the link you pasted is stored. Without yt-dlp
(`pip install 'openspan03[webcams]'`, included in the Docker image) a page link shows
`resolver_missing` and the sentence that says how to enable it; direct links still work.
All reasons: docs/sources.md ("Coded reasons").

**Delay.** Expect the picture to be 5 to 15 seconds behind the real scene (one to two
segments of the HLS stream, a few seconds more for YouTube). The questions are about the
scene a few seconds ago, not right now.

## Whose terms apply

**The list is a convenience, not a licence.** Every feed belongs to its owner and is subject to
the owner's terms of use. For the feeds hosted on YouTube, YouTube's Terms of Service apply as
well, and they bar accessing the service by automated means without YouTube's written
permission. Open-Span-03 does not grant any right to use a feed and has not asked any owner for
permission. **You are responsible for reading a feed's terms and following them for your use**
(personal or commercial, at home or published). A pasted link is your choice in the same way.
Feeds also go offline, move, get a new address or are taken down: that shows as a reason
(`feed_ended`, `feed_removed`, `unreachable`, ...), not as an error of Open-Span-03. Do not point
it at a camera you are not allowed to watch. Keep to a few questions a minute per feed.

Each entry of the shipped list shows what its owner's terms say, read on 2026-12-14: in the app
(the Public cams page: the owner, the status in words, the quoted sentence, a note and a link to
the terms page, on the card and again when you choose **Watch this**), in `GET /webcams`
(`terms`, `terms_status`), in the MCP tool `list_public_cams`, and in the table below. The
three statuses:

| Status | In the app | Meaning | Entries |
|---|---|---|---|
| `permits` | Owner permits this use | The owner states open or free use that covers this, quoted. | 7 |
| `restricts` | Owner's terms restrict this use | The terms limit automated access, software use, embedding, redistribution or commercial use in a way that plausibly covers watching a feed with this software. | 21 |
| `unclear` | Terms unclear | No terms were found, they could not be read, or they do not address this use. The quote is then the closest sentence, or YouTube's own clause for a feed that is only on YouTube; the note says which. | 23 |

A status is a reading of the owner's words on one day, not legal advice, and where terms are
about a website rather than the feed itself the note says so. Entries marked `restricts` or
`unclear` are **included on purpose, with their terms shown, so that you can decide**: the app
marks them but does not block or hide them.

**Removing or replacing the list.** Set `OPENSPAN03_WEBCAMS_FILE` to the path of your own list
(same format as below, `{"version": 1, "cams": [...]}` with the shipped fields): it is used
instead of `demos/webcams.json`. Copy the shipped file, delete the entries you do not want and
point the setting at the copy; a path that does not exist gives an empty gallery. Files in
`webcams.d/` ([Add your own](#add-your-own)) are added on top of whichever list is used.
Pasting a link by hand does not need the list at all.

**If you own a feed** and want it taken out of the list or its terms described differently, open
an issue in the project's issue tracker on GitHub (or use the private reporting described in
[SECURITY.md](../SECURITY.md) if you would rather not post it publicly). The entry is then
removed or corrected.

## The list that ships

`GET /webcams` serves `demos/webcams.json`: 51 feeds, pointers only (no frames or clips are in the
repository). Each entry has the owner, the page it comes from, the owner's terms
(quoted, with their URL), the date they were read (2026-12-14), the camera's time zone, a short
description of what it showed on the day it was checked, and questions compiled with the
built-in compiler and checked by hand.

**Terms.** Each entry has the machine-readable `terms_status` and a `terms` object: `statement`
(a short sentence quoted as the owner wrote it, in its original language), `url` (the page it was
read on), and optionally `gist` (an English gist of a quote in another language) and `note`
(what to know: personal use only, no automated access, embedding only through the owner's
player, no terms page found). `checked_on` is the day the page was read. See [Whose terms
apply](#whose-terms-apply) for what the statuses mean; the table is
[below](#the-terms-of-every-entry).

**Tried and left out.** NPS webcam pages (no stream on the page, only a link to a YouTube
channel); 511 Alberta (the page is a script app and its camera API needs a key; no stream
address found); the Jackson Hole town square stream (its owner has switched embedding off);
Niagara Falls (EarthCam: a blank purple picture when checked); a Kilauea east-crater stream and
an aurora stream (fog, nothing to see when checked); a dark Canmore side street, an Algonquin Park
view and a Banff Centre view (black frames at night); a few others that gave a poor or repeated
picture. Feeds go offline and move: this is a snapshot of one evening.

### Add your own

Put a JSON file in `<data dir>/webcams.d/` (or the directory `OPENSPAN03_WEBCAMS_DIR`):

```json
{"version": 1, "cams": [
  {"id": "my-feeder", "title": "My bird feeder", "place": "Somewhere", "category": "bird",
   "link": "https://www.youtube.com/watch?v=...", "timezone": "America/Edmonton",
   "asks": ["Is a bird at the feeder?", "How many birds are in view?"]}
]}
```

Only `id`, `title`, `place`, `category`, `link` and `asks` (one to four plain questions,
compiled like the shipped ones, or `{question, spec}`) are needed. `owner`, `terms`
(`{statement, url?, gist?, note?}`), `terms_status`, `source_page`, `checked_on`, `shows`, `caveat` and
`timezone` are optional. `link_kind` is worked out from the link. Your entries appear in
`GET /webcams` after the shipped ones with `source: "local"` (the UI says "added on this
install"). They never replace the shipped list; an entry with the id of a shipped one wins, and
says so in `note`. A bad entry is left out and reported with its file and position in
`GET /webcams/problems` and in the log; the other entries and the shipped list still load.
Files are read again when they change. The terms of a feed you add are your responsibility.

## The terms of every entry

Read on 2026-12-14 from the owner's own pages (and YouTube's terms, https://www.youtube.com/t/terms,
for the feeds hosted there). The quotes are as written on those pages on that day; pages change.
This table is generated from `demos/webcams.json` (`tools/check-docs --write-webcams`) and
checked by `./x docs`.

<!-- webcam-terms:begin (generated by tools/check-docs --write-webcams; do not edit) -->

| id | owner | status | what the terms say (quoted) | note | terms page |
|---|---|---|---|---|---|
| `caltrans-us101-moorpark` | California Department of Transportation (Caltrans), District 7 | permits | “In general, information presented on this website, unless otherwise indicated, is considered in the public domain. It may be distributed or copied as permitted by law.” | Stated 'in general'; Caltrans also uses copyrighted data that may need extra permission. | [terms](https://dot.ca.gov/conditions-of-use) |
| `caltrans-i110-1st-st` | California Department of Transportation (Caltrans), District 7 | permits | “In general, information presented on this website, unless otherwise indicated, is considered in the public domain. It may be distributed or copied as permitted by law.” | Stated 'in general'; Caltrans also uses copyrighted data that may need extra permission. | [terms](https://dot.ca.gov/conditions-of-use) |
| `caltrans-sr47-long-beach` | California Department of Transportation (Caltrans), District 7 | permits | “In general, information presented on this website, unless otherwise indicated, is considered in the public domain. It may be distributed or copied as permitted by law.” | Stated 'in general'; Caltrans also uses copyrighted data that may need extra permission. | [terms](https://dot.ca.gov/conditions-of-use) |
| `caltrans-i80-donner-summit` | California Department of Transportation (Caltrans), District 3 | permits | “In general, information presented on this website, unless otherwise indicated, is considered in the public domain. It may be distributed or copied as permitted by law.” | Stated 'in general'; Caltrans also uses copyrighted data that may need extra permission. | [terms](https://dot.ca.gov/conditions-of-use) |
| `nasa-iss-live` | NASA | permits | “NASA content – images, audio, video, and media files used in the rendition of 3-dimensional models, such as texture maps and polygon data in any format – generally are not subject to copyright in the United States.” | Stated for NASA content in general; the feed is NASA's own YouTube stream. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.nasa.gov/nasa-brand-center/images-and-media/) |
| `usgs-kilauea-v3cam` | U.S. Geological Survey, Hawaiian Volcano Observatory | permits | “Sources/Usage: Public Domain.” | Stated on the USGS page of this webcam; the feed is USGS's own YouTube stream. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.usgs.gov/observatories/hvo/v3cam-kilauea-volcano-hawaii-south-halemaumau-crater) |
| `usfws-nctc-eagle-nest` | U.S. Fish and Wildlife Service | permits | “All Service-owned or developed graphics are in the public domain and are copyright free to the end user.” | Written about Service-owned graphics on its web pages; the feed is uploaded by the Service's own YouTube channel. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.fws.gov/policy-library/115fw8) |
| `cornell-feederwatch-sapsucker` | Cornell Lab of Ornithology | unclear | “By using the All About Birds live cams page, you also agree to accept the terms of use for Youtube API service.” | Cornell's terms limit downloading to 'personal and noncommercial use' where content is offered for download; they do not mention viewing by software. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.birds.cornell.edu/home/terms-of-use/) |
| `cornell-feederwatch-ontario` | Cornell Lab of Ornithology | unclear | “By using the All About Birds live cams page, you also agree to accept the terms of use for Youtube API service.” | Cornell's terms limit downloading to 'personal and noncommercial use' where content is offered for download; they do not mention viewing by software. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.birds.cornell.edu/home/terms-of-use/) |
| `cornell-panama-hummingbirds` | Cornell Lab of Ornithology, with explore.org | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Hosted with explore.org: personal, non-commercial use only, and embedding its live streams needs explore.org's contact. Cornell Lab's terms also apply. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `bigbear-eagle-nest` | Friends of Big Bear Valley (FOBBV) | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site (its livestream page was read). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `aef-nefl-eagle-nest` | American Eagle Foundation | restricts | “use any robot, spider, scraper or other automated means to access the Website or any of AEF’s accounts, computer systems or networks without AEF’s express written permission.” | Website terms: materials for personal, informational, non-commercial use only and not to be redistributed. The cam itself runs on YouTube. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://eagles.org/terms-conditions/) |
| `explore-burrowing-owls` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `cornell-royal-albatross` | Cornell Lab of Ornithology | unclear | “By using the All About Birds live cams page, you also agree to accept the terms of use for Youtube API service.” | Cornell's terms limit downloading to 'personal and noncommercial use' where content is offered for download; they do not mention viewing by software. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.birds.cornell.edu/home/terms-of-use/) |
| `explore-penguin-nest-patagonia` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `okaukuejo-waterhole` | Namibia Wildlife Resorts | restricts | “(b) using any data mining, robots or similar data gathering or extraction methods;” | Website terms: personal and non-commercial purposes only; framing is also barred. How far they reach the YouTube feed is not stated. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.nwr.com.na/terms-and-conditions/) |
| `tembe-elephant-park` | Africam (Tembe Elephant Park) | restricts | “Use any robot, spider, scraper, automated script, or manual harvesting process to access, monitor, download, or copy Site content, or use any Africam video streams, audio, photography, or user Submissions to train, fine-tune, or validate artificial intelligence (AI) or machine learning models;” | Personal, non-commercial viewing only; restreaming, embedding and commercial use are also barred. Terms revised 2026-11-16. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://mycommunity.africam.com/terms) |
| `tortilis-amboseli-waterhole` | Africam (Tortilis Camp) | restricts | “Use any robot, spider, scraper, automated script, or manual harvesting process to access, monitor, download, or copy Site content, or use any Africam video streams, audio, photography, or user Submissions to train, fine-tune, or validate artificial intelligence (AI) or machine learning models;” | Personal, non-commercial viewing only; restreaming, embedding and commercial use are also barred. Terms revised 2026-11-16. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://mycommunity.africam.com/terms) |
| `explore-giant-panda-gengda` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `explore-sea-lion-beach` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `explore-kitten-rescue` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `explore-puppy-playroom` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `monterey-kelp-forest` | Monterey Bay Aquarium | restricts | “Refrain from accessing the Online Services other than through the interface we provide—including, but not limited to, by using any robot, spider, scraper, or other automated means” | The aquarium offers the cams for free public viewing on its live cams page, for private, non-commercial use; the cam itself runs on YouTube. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.montereybayaquarium.org/about-us/terms-of-use) |
| `monterey-jelly-cam` | Monterey Bay Aquarium | restricts | “Refrain from accessing the Online Services other than through the interface we provide—including, but not limited to, by using any robot, spider, scraper, or other automated means” | The aquarium offers the cams for free public viewing on its live cams page, for private, non-commercial use; the cam itself runs on YouTube. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.montereybayaquarium.org/about-us/terms-of-use) |
| `vrf-revelstoke` | Virtual Railfan, Inc. | restricts | “Recording, duplication, distribution or re-streaming Virtual Railfan, Inc. content is strictly prohibited without prior consent of Virtual Railfan.” | Open-Span-03 does not re-stream; it records only what you set up. Watching by software is not named, but recording and duplication are. Screenshots with attribution are allowed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://virtualrailfan.com/duplication-policy/web) |
| `vrf-fort-madison` | Virtual Railfan, Inc. | restricts | “Recording, duplication, distribution or re-streaming Virtual Railfan, Inc. content is strictly prohibited without prior consent of Virtual Railfan.” | Open-Span-03 does not re-stream; it records only what you set up. Watching by software is not named, but recording and duplication are. Screenshots with attribution are allowed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://virtualrailfan.com/duplication-policy/web) |
| `vrf-flagstaff` | Virtual Railfan, Inc. | restricts | “Recording, duplication, distribution or re-streaming Virtual Railfan, Inc. content is strictly prohibited without prior consent of Virtual Railfan.” | Open-Span-03 does not re-stream; it records only what you set up. Watching by software is not named, but recording and duplication are. Screenshots with attribution are allowed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://virtualrailfan.com/duplication-policy/web) |
| `railstream-fostoria` | RailStream | restricts | “This license does not include any resale or commercial use of this site or its contents; any collection and use of any product listings, descriptions, or prices; any derivative use of this site or its contents; or any use of data mining, robots, or similar data gathering and extraction tools.” | Website terms; they also bar rebroadcast or retransmission without written consent. The cam itself runs on YouTube. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://railstream.net/information/termsofservice) |
| `railcam-netherlands-helmond` | RailCam Netherlands | unclear | “© 2026 Railcam Netherlands \| All rights reserved” | Only a copyright footer; no terms page found on the owner's site. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://railcam.nl/about-2/) |
| `lax-runways-24-25` | AirlineVideosLive+ | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site (its FAQ was read). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `heathrow-airport-live` | BIG JET TV | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms for the feed found; the owner's terms page found is for its shop only. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `dublin-port-city-view` | Dublin Port Company | unclear | “This website contains material which is owned by or licensed to us. This material includes, but is not limited to, the design, layout, look, appearance, videos and graphics. Reproduction is prohibited other than in accordance with the copyright notice, which forms part of these terms and conditions.” | The copyright notice it refers to was not found. Viewing by software is not addressed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.dublinport.ie/terms-of-use/) |
| `southampton-port-cam` | Solent Ships | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site (only a privacy page). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `boatnerd-port-huron` | BoatNerd | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site (its copyright page had no text). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `explore-banzai-pipeline` | explore.org (explore Annenberg LLC), with the camera's host | restricts | “you will not use any robot, spider, other automatic device, or manual process to monitor or copy our web pages or the content contained herein, without the prior written consent of explore.” | Personal, non-commercial use only; embedding its live streams needs explore.org's contact. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://explore.org/terms-of-service) |
| `pacifica-pier-beach` | Chamberlin Nature | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site (PacificaView pages read). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `earthcam-times-square-north` | EarthCam, Inc. | restricts | “no copying, redistribution, retransmission, publication or commercial exploitation of downloaded material will be permitted without the express written permission of EarthCam and the copyright owner.” | Members may download one copy for personal, non-commercial home use only. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.earthcam.com/myearthcam/tos.php) |
| `earthcam-abbey-road` | EarthCam, Inc. | restricts | “no copying, redistribution, retransmission, publication or commercial exploitation of downloaded material will be permitted without the express written permission of EarthCam and the copyright owner.” | Members may download one copy for personal, non-commercial home use only. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.earthcam.com/myearthcam/tos.php) |
| `earthcam-dublin-temple-bar` | EarthCam, Inc. | restricts | “no copying, redistribution, retransmission, publication or commercial exploitation of downloaded material will be permitted without the express written permission of EarthCam and the copyright owner.” | Members may download one copy for personal, non-commercial home use only. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.earthcam.com/myearthcam/tos.php) |
| `ann-shibuya-crossing` | ANNnewsCH (TV Asahi) | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | Terms page could not be read (the owner's TV Asahi site refused the request); none found for this feed. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `venice-rialto-bridge` | I Love You Venice | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found for the owner. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `amsterdam-dam-square` | Now4Rent | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms for the feed found; the general terms found on now4rent.nl are a property-rental company's. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `palisades-tahoe-village` | Ozolio Live (Palisades Tahoe) | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found (the owner's Ozolio and Palisades Tahoe pages tried returned not found). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `banff-sunshine-standish` | Banff Sunshine Village | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site (its privacy page was read). The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `whistler-olympic-plaza` | Whistler Blackcomb (GoWhistler channel) | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found on the owner's site. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `spaceflightnow-launch-pad-live` | Spaceflight Now | unclear | “You may view, download, and print Content for your own personal, non-commercial use.” | Personal, non-commercial use only; any other use of video needs written permission. Viewing by software is not addressed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://spaceflightnow.com/copyright-notice/) |
| `nsf-starbase-live` | NASASpaceflight | unclear | “The footage may only be used for non-commercial purposes.” | The policy is about re-sharing its live streams on social media; other uses need an email to the owner. Viewing by software is not addressed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://www.nasaspaceflight.com/content-use-policy/) |
| `canmore-main-street` | CanmoreAlberta.com | unclear | “you may download one copy of the materials on any single computer for your personal, noncommercial home use only, provided you keep intact all copyright and other proprietary notices.” | The same terms call any other use of the materials a violation; viewing by software is not addressed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission. | [terms](https://canmorealberta.com/terms-of-use) |
| `calgary-skyline` | DELTATECH Calgary | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found for the owner. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `calgary-central-memorial-park` | DELTATECH Calgary | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found for the owner. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |
| `vancouver-cambie-bridge` | Vancouver Yaletown Live | unclear | “access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission” | No terms page found for the owner. The quote is from YouTube's terms, which apply to this feed. | [terms](https://www.youtube.com/t/terms) |

<!-- webcam-terms:end -->

## Checked live on 2026-12-09 (`./x test-net` with `OPENSPAN03_NET_QUICK=1`)

Every entry above, one after the other in two parallel runs, 30 s each through the full app
(link service, ffmpeg source, runtime) with a fake inference backend, on a shared machine:
**rough numbers, not a measurement**. "First frame" is from turning the monitor on; "rate" is
frames received per second between about 12 s and 30 s (the runtime samples at 5 fps at most);
"dropped" is frames the runtime did not take (latest wins). A frame of each was saved and looked
at: all 51 were live scenes (not an offline card or a frozen picture); most were at night in
their own time zone when checked.

| id | category | link | terms | first frame | rate | dropped |
|---|---|---|---|---|---|---|
| `caltrans-us101-moorpark` | street | direct | permits | 19.5 s | 4.96 fps | 0 |
| `caltrans-i110-1st-st` | skyline | direct | permits | 2.7 s | 5.04 fps | 0 |
| `caltrans-sr47-long-beach` | harbour | direct | permits | 3.1 s | 4.99 fps | 0 |
| `caltrans-i80-donner-summit` | weather | direct | permits | 2.7 s | 4.96 fps | 0 |
| `nasa-iss-live` | space | resolved | permits | 3.7 s | 4.35 fps | 14 |
| `usgs-kilauea-v3cam` | landscape | resolved | permits | 4.6 s | 4.56 fps | 11 |
| `usfws-nctc-eagle-nest` | wildlife | resolved | permits | 5.0 s | 4.51 fps | 9 |
| `cornell-feederwatch-sapsucker` | bird | resolved | unclear | 5.4 s | 4.66 fps | 8 |
| `cornell-feederwatch-ontario` | bird | resolved | unclear | 4.6 s | 4.61 fps | 6 |
| `cornell-panama-hummingbirds` | bird | resolved | restricts | 5.0 s | 4.6 fps | 7 |
| `bigbear-eagle-nest` | bird | resolved | unclear | 5.2 s | 4.75 fps | 4 |
| `aef-nefl-eagle-nest` | bird | resolved | restricts | 4.8 s | 4.89 fps | 4 |
| `explore-burrowing-owls` | bird | resolved | restricts | 4.9 s | 4.49 fps | 10 |
| `cornell-royal-albatross` | bird | resolved | unclear | 5.1 s | 4.54 fps | 11 |
| `explore-penguin-nest-patagonia` | bird | resolved | restricts | 5.1 s | 4.89 fps | 7 |
| `okaukuejo-waterhole` | wildlife | resolved | restricts | 5.6 s | 3.95 fps | 23 |
| `tembe-elephant-park` | wildlife | resolved | restricts | 5.9 s | 4.36 fps | 17 |
| `tortilis-amboseli-waterhole` | wildlife | resolved | restricts | 5.1 s | 4.57 fps | 13 |
| `explore-giant-panda-gengda` | wildlife | resolved | restricts | 5.3 s | 4.6 fps | 5 |
| `explore-sea-lion-beach` | wildlife | resolved | restricts | 5.1 s | 4.35 fps | 9 |
| `explore-kitten-rescue` | wildlife | resolved | restricts | 5.6 s | 4.2 fps | 18 |
| `explore-puppy-playroom` | wildlife | resolved | restricts | 5.8 s | 2.94 fps | 6 |
| `monterey-kelp-forest` | aquarium | resolved | restricts | 5.3 s | 4.34 fps | 9 |
| `monterey-jelly-cam` | aquarium | resolved | restricts | 4.3 s | 3.96 fps | 12 |
| `vrf-revelstoke` | rail | resolved | restricts | 4.9 s | 4.87 fps | 4 |
| `vrf-fort-madison` | rail | resolved | restricts | 4.8 s | 4.53 fps | 8 |
| `vrf-flagstaff` | rail | resolved | restricts | 5.4 s | 4.1 fps | 16 |
| `railstream-fostoria` | rail | resolved | restricts | 4.5 s | 3.85 fps | 14 |
| `railcam-netherlands-helmond` | rail | resolved | unclear | 6.4 s | 3.13 fps | 6 |
| `lax-runways-24-25` | airport | resolved | unclear | 6.2 s | 3.64 fps | 8 |
| `heathrow-airport-live` | airport | resolved | unclear | 4.7 s | 4.17 fps | 5 |
| `dublin-port-city-view` | harbour | resolved | unclear | 10.8 s | 3.46 fps | 10 |
| `southampton-port-cam` | harbour | resolved | unclear | 5.1 s | 3.6 fps | 8 |
| `boatnerd-port-huron` | harbour | resolved | unclear | 4.6 s | 4.9 fps | 3 |
| `explore-banzai-pipeline` | beach | resolved | restricts | 13.4 s | 2.9 fps | 0 |
| `pacifica-pier-beach` | beach | resolved | unclear | 6.9 s | 2.95 fps | 7 |
| `earthcam-times-square-north` | street | resolved | restricts | 7.0 s | 2.79 fps | 0 |
| `earthcam-abbey-road` | street | resolved | restricts | 5.2 s | 3.27 fps | 0 |
| `earthcam-dublin-temple-bar` | street | resolved | restricts | 7.2 s | 3.4 fps | 2 |
| `ann-shibuya-crossing` | street | resolved | unclear | 5.1 s | 4.54 fps | 9 |
| `venice-rialto-bridge` | street | resolved | unclear | 3.9 s | 4.66 fps | 7 |
| `amsterdam-dam-square` | street | resolved | unclear | 4.9 s | 4.65 fps | 3 |
| `palisades-tahoe-village` | mountain | resolved | unclear | 9.4 s | 3.31 fps | 0 |
| `banff-sunshine-standish` | mountain | resolved | unclear | 4.9 s | 4.88 fps | 4 |
| `whistler-olympic-plaza` | mountain | resolved | unclear | 5.7 s | 3.25 fps | 0 |
| `spaceflightnow-launch-pad-live` | space | resolved | unclear | 6.7 s | 3.86 fps | 28 |
| `nsf-starbase-live` | space | resolved | unclear | 4.5 s | 4.94 fps | 2 |
| `canmore-main-street` | street | resolved | unclear | 6.2 s | 4.2 fps | 20 |
| `calgary-skyline` | skyline | resolved | unclear | 5.3 s | 2.55 fps | 0 |
| `calgary-central-memorial-park` | street | resolved | unclear | 6.4 s | 3.79 fps | 2 |
| `vancouver-cambie-bridge` | street | resolved | unclear | 9.5 s | 2.85 fps | 6 |

## Longer run on the first seven (`./x test-net`, opt-in, never in the gate)

One run on 2026-12-09 (evening, US time), 75 s per cam through the full runtime with a fake
inference backend, on a shared machine: **rough numbers, not a measurement**. "Frames" are
frames the runtime received against 5 fps times the time after the first frame. "Recover" is
seconds until frames flow again after ffmpeg is killed, and after the held address is
invalidated and ffmpeg killed (the page is looked up again).

| cam | first frame | frames / expected | dropped | ffmpeg CPU | recover: kill / re-lookup | frame saved, seen |
|---|---|---|---|---|---|---|
| caltrans-us101-moorpark | 3.0 s | 312 / 360 | 4 | 6% | 3.3 s / 3.8 s | live freeway at dusk, traffic, Caltrans overlay with date |
| caltrans-i110-1st-st | 2.7 s | 329 / 362 | 1 | 5% | 3.4 s / 3.4 s | live freeway at night, downtown towers, timestamp 1 minute off real time |
| caltrans-sr47-long-beach | 12.6 s | 278 / 312 | 0 | 5% | 3.7 s / 3.7 s | live overpass at dusk, a truck, port lights |
| caltrans-i80-donner-summit | 2.7 s | 328 / 362 | 0 | 7% | 3.8 s / 3.6 s | live snowy highway at night, lamps, no vehicles |
| nasa-iss-live | 4.6 s | 248 / 352 | 34 | 5% | 4.4 s / 10.4 s | live view of the Earth's limb with station arm and panel (no overlay) |
| usgs-kilauea-v3cam | 7.6 s | 225 / 337 | 34 | 2% | 5.9 s / 7.4 s | live crater, two glowing lava vents, steam, USGS mark |
| usfws-nctc-eagle-nest | 7.9 s | 195 / 336 | 19 | 3% | 8.7 s / 6.1 s | live infrared night view of a large stick nest, no eagle, date overlay |

The YouTube feeds delivered 3.7 to 4.1 fps of 5 (their segments are 5 s long and the second
half of the window includes two forced restarts); the Caltrans feeds 4.9 to 5.0 fps. The
age of the live edge could not be read for any feed (the playlists do not stamp
segments reliably; the one figure produced, minutes, is not credible and is not used).
An ended YouTube broadcast gave `feed_ended` and a link no extractor knows gave
`unsupported_link`, both on the resolve-check and on the monitor's health.
