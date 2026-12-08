# Licensed international newsroom intake pilot

This read-only pilot is not a live production adapter. It is disabled by default, does not persist licensed content to the public repository, and never downloads AP renditions, incurs item purchase acknowledgments, or publishes stories.

- Reuters: https://reutersagency.com/content-delivery-platforms/reuters-connect/
- AP: https://developer.ap.org/ap-media-api/
- AFP: https://www.afp.com/en/our-offer/afp-api
- BBC: obtain permission for business RSS / content usage.
- CNN: https://www.cnnnewsource.com/

Run `python licensed_intake.py` on an authorized private runtime, only after the provider confirms access and usage terms. For a publisher-provided RSS/Atom feed with full content, set the provider prefix (REUTERS, AFP, BBC, CNN, or AP) followed by _LICENSED_FEED_AUTHORIZED=true, _LICENSED_FEED_URL, _LICENSED_FEED_HOST, and optional _LICENSED_FEED_BEARER. This is a generic RSS/Atom validator, not an assertion that each publisher offers this delivery format. Only actual provider-supplied endpoints may be used. No secrets in Git or logs.

AP: set AP_MEDIA_AUTHORIZED=true, AP_MEDIA_API_KEY, and AP_MEDIA_PRODUCT_ID (the numeric product ID supplied under your subscription). The metadata pilot requests in_my_plan=true and does not download any renditions. It counts fresh, relevant, included NITF candidates, not full text. Official API docs: https://api.ap.org/media/v/docs/Feed.htm and https://api.ap.org/media/v/docs/Rendition_Download.htm.

Before production integration, confirm the subscription, translation/redistribution and AI usage rights, private state storage, retention rules, delivery format, and explicit cost cap. Keep public discovery separate from licensed article evidence. No credentials or subscriptions have been configured by this change.
