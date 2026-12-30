---
title: e-Ink Displays
---

# e-Ink Displays {#settings-eink-displays}

Administrators manage local displays under **Settings → e-Ink Displays**. Enter an **OBS address** reachable from the display's Wi-Fi, such as `http://192.168.1.20:8080`. Use the same origin as the **Custom Server** in the TRMNL Wi-Fi portal.

For each device, enter its name and MAC address and select the **TRMNL API** protocol. Choose a public or read-only Visu page, the native resolution and the refresh interval in seconds. The aspect ratio controls the usable area within that resolution. OBS centers the Visu with white borders when the aspect ratios differ. Device configuration takes effect on save. Removing a device denies its subsequent requests.

## Install the renderer

Install Pillow in the OBS backend environment.

```sh
python -m pip install -r requirements-eink.txt
```

OBS uses the selected Visu page's grid and widget positions. **Value Display** shows current values and the configured secondary value, including when the Visu uses a chart or gauge. **Info** shows primary and additional values. **Text** uses the configured alignment and font size. **Weather** uses the configured provider and displays temperature, selected measurements and the forecast as space permits. **Room Temperature Controller** shows target and actual temperatures on a monochrome dial. **Calendar List** groups events by date and honors the configured date range, separator, time and location. Other widgets leave their grid cells empty. The monochrome layout omits embedded text images, animations and color styles.

OBS renders in the background after the first device request and serves the last successful image. The first request can arrive before that image is ready. OBS logs the affected page when rendering fails. Automated capture supports anonymous read access, and firmware must send `ID` and `Access-Token` when downloading the rendered image.

An existing YAML test-image configuration applies until you first save this settings panel. The saved configuration then controls the TRMNL API.
