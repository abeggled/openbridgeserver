---
title: e-Ink Displays
---

# e-Ink Displays {#settings-eink-displays}

Administrators manage local displays under **Settings → e-Ink Displays**. Enter an **OBS address** reachable from the display's Wi-Fi, such as `http://192.168.1.20:8080`. Use the same origin as the **Custom Server** in the TRMNL Wi-Fi portal.

For each device, enter its name and MAC address and select the **TRMNL API** protocol. Choose a public or read-only Visu page, the native resolution and the refresh interval in seconds. The aspect ratio controls the usable area within that resolution. OBS centers the Visu with white borders when the aspect ratios differ. Device configuration takes effect on save. If it has been changed elsewhere in the meantime, for example in a second browser tab, OBS saves nothing and asks you to reload the page. Removing a device denies its subsequent requests.

OBS uses the selected Visu page's grid and widget positions. **Value display** shows the current value and the configured secondary value. If a rule calculates the value, only the unit entered in that rule is shown. As in the Visu, the modes **Value + History**, **Gauge arc** and **Gauge circle** add a history line or a scale and leave out the secondary value. **History** draws a line or bars over the configured time range, with value and time axes. It shows exactly one series and leaves out any others; OBS averages bars that would become too narrow. **Info** shows primary and additional values. **Text** uses the configured alignment and font size. **Weather** uses the configured provider and displays temperature, selected measurements and the forecast as space permits. **Room temperature controller** shows target and actual temperatures on a monochrome dial. **Event list** groups events by date and honors the configured date range, separator, time and location. Other widgets leave their grid cells empty. The monochrome layout omits embedded text images, animations and color styles.

OBS renders the page anew on every device request; only requests less than 30 seconds apart share an image. If that takes longer than eight seconds or fails, the display receives the last successful image. If there is none yet, it shows a notice with the device name and the reason, and asks again within five minutes. Texts appear in the language from the general settings, and in German for Swiss German. OBS logs the affected page when rendering fails. Pages protected by a PIN or login cannot be selected. The image address contains a key that only gives access to the image of this display, so do not share it.
