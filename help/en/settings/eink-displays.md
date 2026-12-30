---
title: e-Ink Displays
---

# e-Ink Displays {#settings-eink-displays}

Administrators manage local displays under **Settings → e-Ink Displays**. Enter an **OBS address** reachable from the display's Wi-Fi, such as `http://192.168.1.20:8080`. Use the same origin as the **Custom Server** in the TRMNL Wi-Fi portal.

For each device, enter its name and MAC address and select the **TRMNL API** protocol. Choose a public or read-only Visu page, the native resolution and the refresh interval in seconds. The aspect ratio controls the usable area within that resolution. OBS centers the Visu with white borders when the aspect ratios differ. Device configuration takes effect on save. Removing a device denies its subsequent requests.

OBS uses the selected Visu page's grid and widget positions. **Value display** shows current values and the configured secondary value, including when the Visu uses a chart or gauge. **Info** shows primary and additional values. **Text** uses the configured alignment and font size. **Weather** uses the configured provider and displays temperature, selected measurements and the forecast as space permits. **Room temperature controller** shows target and actual temperatures on a monochrome dial. **Event list** groups events by date and honors the configured date range, separator, time and location. Other widgets leave their grid cells empty. The monochrome layout omits embedded text images, animations and color styles.

OBS renders the page anew on every device request; only requests less than 30 seconds apart share an image. If that takes longer than eight seconds or fails, the display receives the last successful image. If there is none yet, it shows a notice with the device name and the reason, and asks again within five minutes. Texts appear in the language from the general settings, and in German for Swiss German. OBS logs the affected page when rendering fails. Pages protected by a PIN or login cannot be selected. The display firmware must send `ID` and `Access-Token` when downloading the image.

## Ready-made image via config.yaml

Displays set up in this tab need no entry in `config.yaml`. The optional `trmnl` section serves a ready-made image without a Visu page. You or a script of your own provide it as a file:

```yaml
trmnl:
  base_url: http://192.168.1.20:8080   # OBS address reachable by the display; empty = off
  image_path: /data/trmnl.bmp          # 1-bit BMP with 800 × 480 pixels, or PNG
  refresh_rate: 300                    # seconds, 60 to 86400
```

Every device that asks receives this image. The section applies only until you save in this tab for the first time. After that, only the saved device configuration counts and you can delete the section. Until then, the tab suggests the address from `base_url`, provided it contains no path.
