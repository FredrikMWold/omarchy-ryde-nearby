# Ryde nearby

An Omarchy bar widget that opens a native QML panel of available Ryde and Voi scooters
near the device's current location.

## Install

```sh
omarchy plugin add https://github.com/FredrikMWold/omarchy-ryde-nearby.git --enable
```

The repository root contains `manifest.json` and is installed at
`~/.config/omarchy/plugins/fredrik.ryde-nearby`. Update with
`omarchy plugin update fredrik.ryde-nearby`.

## Setup and use

The install roots are `python` and `qt6-location`. The plugin
checks functional requirements before loading the map and presents an
Omarchy-native setup view when anything is missing. Its setup button opens a
visible Omarchy terminal and uses `omarchy pkg add`.

Click the scooter icon in the bar to open the panel. The map uses
CARTO tiles using OpenStreetMap data and public GBFS feeds through Entur.

Your position is used locally to select the closest Ryde service area and
calculate distances; it is not sent to Entur. Without an eligible OwnTracks
fix or a saved manual position, the panel shows **Location unknown** and
offers a place/address search through Entur's
Norwegian geocoder. Only searches you explicitly submit are sent to Entur.

Select a search result, drag the map to fine-tune the position under the
crosshair, then choose **Use map center**. The location button in the panel
header also lets you search or move an existing position. Manual positions
are labelled and saved locally under
`~/.local/state/fredrik.ryde-nearby/location.json` (or `$XDG_STATE_HOME`) and
override OwnTracks across refreshes and restarts. Choose **Use OwnTracks**
to clear the override and return to the latest phone position.

### OwnTracks over Tailscale

The widget starts its own receiver when `$XDG_STATE_HOME/fredrik.ryde-nearby/owntracks.json`
(default `~/.local/state/fredrik.ryde-nearby/owntracks.json`) contains
`{"computer":"<computer Tailscale IPv4>","phone":"<phone Tailscale IPv4>"}`.
Reload the plugin after changing addresses. The listener binds to `tailscale0`
and accepts only the configured phone. Use OwnTracks HTTP mode with
`http://<computer Tailscale IPv4>:8083/location` (Tailscale encrypts transport).
No separate service or password is required.

The latest valid phone fix (reported accuracy within 1 km) is saved in
`phone.json` beside `owntracks.json` even while a manual override is active.
It never expires. The panel shows its age separately from scooter freshness.
Delayed reports cannot overwrite newer fixes. The normal scooter cache also
includes the position.

Qt Location and the GBFS feeds do not provide elevation. The plugin therefore
caches a broad one-degree SRTM1 terrain tile from the public AWS Terrain Tiles
dataset and performs elevation sampling locally. It never sends the precise
user or scooter coordinates to an elevation API.

The map displays nearby available scooters within 1.5 kilometres.
Entur feeds are fetched with the required `ET-Client-Name` header. If one
operator is unavailable, the other remains visible with a warning.
Outlines use muted versions of [Ryde green](https://www.ryde-technology.com/)
(`#65B747`) and [Voi coral](https://apps.apple.com/no/app/id1395921017) (`#D97972`).
Mixed clusters are split between both colors. The nearest scooter and bar
indicator consider both providers.

Data is prefetched every minute and cached under
`~/.cache/fredrik.ryde-nearby/data.json`, so the panel opens immediately. The
bar uses a centered scooter icon with a proximity dot: green within 50 m,
yellow within 100 m, orange within 250 m, and red beyond 250 m or when no
scooter is available. A hollow dot means the visible data is cached or the
latest refresh failed.

When local terrain confidence is sufficient, the dot applies an uphill-only
effort penalty based on Naismith's rule: one metre of confident ascent counts
as roughly 8.33 metres of flat distance after a 5 m terrain allowance. This
can promote a proximity band, such as orange to red, but downhill never makes
a scooter appear closer. The adjustment affects only the indicator color and
is not presented as route distance or route grade.

Panel surfaces, markers, text, and light/dark map tiles follow the active
Omarchy theme. Geofence polygons are not shown because the feed's zone rules
must be interpreted before a boundary can be labelled accurately.

Map interaction is based on Qt Location's `MapView`. Mouse dragging pans
directly without release acceleration. Scroll vertically with two fingers on
a trackpad or use the mouse wheel to zoom around the pointer without holding
a modifier key. Pinch rotation and tilt are disabled,
and the geographic center is locked for the complete pinch gesture so
releasing it cannot move the map.

Individual scooter coordinates are cached without clustering. The QML panel
clusters them by screen distance at the current zoom level, expands clusters
as the map zooms in, and applies a capped, gentle repulsion to overlapping
individual markers from zoom level 18. Clicking a cluster zooms into it. The
nearest and selected scooters receive additional visual emphasis.

Battery dots and selected-scooter details use `current_fuel_percent` when
available, otherwise the remaining range divided by the vehicle type's
published maximum range.

Keyboard controls: arrows or H/J/K/L pan, `+` and `-` zoom, `C` recentres,
`R` refreshes, `N`/`P` move through scooters, and `X` clears a selection.
Cached refresh failures remain visible without hiding otherwise usable map
data. If neither location source is available, the previous position and scooters
are cleared so they cannot be mistaken for your current location.

Run the location/search regression tests with
`python -B -m unittest discover -p 'test_*.py'` from this repository's root.
