# An address for each cloud desktop

Date: 2026-12-23. Status: approved by the person on 2026-12-23.

## Intent

In the person's words: apps "can have their own domains" through the `*`, and "we had a concern with the desktops using the same domain, because of the cookies, so now that we have this trick we can actually use separate domains for desktops as well".

All desktops share one address, and one sign-in there is good for every desktop the person may open. A page that comes from one desktop can so reach the others in that person's browser. An address for each ends that.

## What it does

- `DESKTOP_URL` takes one `*` in the first part of the name, such as `https://allmachine-desktop-*.example.com`. It becomes the desktop's ID, `main` or `d` and 16 digits. Without a `*` everything stays as it is.
- The ticket, the cookie's session and every request are held to the one desktop the address belongs to. Another desktop's path does not exist there. What another page asks for is refused, except opening the desktop itself.
- People open desktops as before, from the dashboard. Its own `/desktop…/` links lead on to the right address.
- The dashboard's address cannot be one that the `*` could stand for.

## Not this

- The address on the network, `https://LAN_IP:8792`, stays shared: an IP address has no room for a `*`. A port for each desktop would do it and is left for later.
- No address chosen by hand for each desktop.

## Approaches

1. **A `*` in `DESKTOP_URL`** (picked): one setting, nothing to do for a new desktop, and the same proxy rule as for apps.
2. An address in each desktop's settings: friendlier names, but somebody has to fill it in, and the proxy has to know each.
3. A second setting beside `DESKTOP_URL`: two settings for one thing, and a rule for which counts.
