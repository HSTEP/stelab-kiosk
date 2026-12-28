# STELAB Kiosk. Runtime derived from Jeff Kosowsky / Welizard; see LICENSE.
ARG BUILD_FROM=ghcr.io/home-assistant/aarch64-base-debian:trixie-2026.10.0
FROM ${BUILD_FROM} AS vtbuild
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY tty0_override.c /tmp/tty0_override.c
RUN gcc -Wall -shared -fPIC -o /tmp/tty0_override.so /tmp/tty0_override.c -ldl

FROM ${BUILD_FROM}
ARG BUILD_VERSION=1.0.4-rc.5
ENV ADDON_VERSION=${BUILD_VERSION} DISPLAY=:0 \
    S6_SERVICES_GRACETIME=25000 S6_KILL_GRACETIME=15000
RUN export DEBIAN_FRONTEND=noninteractive \
    && apt-get update \
    && apt-get -y --no-install-recommends --with-new-pkgs upgrade \
    && apt-get install -y --no-install-recommends \
    bash jq curl ca-certificates openssh-client util-linux bsdextrautils procps iproute2 patch scrot \
    xserver-xorg-core xserver-xorg-input-libinput libinput-tools udev evtest libxss1 \
    libgl1-mesa-dri libegl-mesa0 libgles2 libgl1 libdrm2 mesa-utils \
    xdotool wmctrl x11-utils xinput x11-xserver-utils x11-xkb-utils libxkbcommon0 \
    openbox tint2 xterm pcmanfm mousepad adwaita-icon-theme dbus-x11 dconf-cli libglib2.0-bin \
    gsettings-desktop-schemas onboard at-spi2-core gir1.2-atspi-2.0 \
    unclutter-xfixes fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji \
    chromium chromium-sandbox pulseaudio-utils libasound2-plugins \
    python3 python3-xlib python3-aiohttp python3-venv git bubblewrap x11vnc novnc \
    libnotify4 libcups2t64 libtss2-esys-3.0.2-0t64 libtss2-mu-4.0.1-0t64 \
    libtss2-tcti-device0t64 mesa-vulkan-drivers xdg-utils \
    && apt-get check \
    && apt list --upgradable > /tmp/remaining-upgrades \
    && ! grep -E '^[^ ]+/' /tmp/remaining-upgrades \
    && dpkg-query -W chromium openssl libc6 \
    && rm -rf /var/lib/apt/lists/* /tmp/remaining-upgrades
RUN useradd --uid 1000 --user-group --home-dir /config/chatgpt/home \
       --no-create-home --shell /bin/bash stelab-ai \
    && useradd --uid 1001 --user-group --home-dir /config/chromium-home \
       --no-create-home --shell /usr/sbin/nologin stelab-browser
COPY --from=vtbuild /tmp/tty0_override.so /usr/lib/tty0_override.so
COPY xorg.conf.default /etc/X11/xorg.conf.default
COPY translations/ /translations/
COPY browser_visibility.py taskbar_session.py timezone_config.py chatgpt_autostart.py chatgpt_install.py stelab_display_idle.py touch_inputs.py browser_profile.py startup_ports.py remote_access.py desktop_session.py kiosk_browser.py /
COPY desktop/ /usr/share/stelab-desktop/
COPY run.sh browser_ctl.py chromium_watchdog.py mouse_touch_inputs.py rest_server.py ai_agents_monitor.py agy_status.py bridge_history.py bridge_ops.py bridge_approvals.py jarvis_bridge.py gesture_commands.json /
COPY agy-autostart.sh /usr/local/bin/stelab-agy-autostart
COPY s6-run.sh /etc/services.d/stelab/run
COPY kiosk-ui.sh /usr/local/bin/kiosk-ui
COPY stelab-browser.sh /usr/local/bin/stelab-browser
COPY stelab-desktop.sh /usr/local/bin/stelab-desktop
COPY stelab-chatgpt.sh /usr/local/bin/stelab-chatgpt
COPY stelab-ai-session.sh /usr/local/bin/stelab-ai-session
COPY stelab-ai-browser.sh /usr/local/bin/stelab-ai-browser
COPY stelab-ai-browser.desktop /usr/share/applications/stelab-ai-browser.desktop
COPY stelab-ai-mimeapps.list /usr/share/stelab-ai-mimeapps.list
COPY openbox-menu.xml /etc/xdg/openbox/stelab-menu.xml
RUN chmod 755 /etc/services.d/stelab/run /usr/local/bin/stelab-browser /run.sh /usr/local/bin/kiosk-ui /usr/local/bin/stelab-desktop /usr/local/bin/stelab-chatgpt /usr/local/bin/stelab-ai-session /usr/local/bin/stelab-ai-browser /usr/local/bin/stelab-agy-autostart \
    && mkdir -p /usr/share/pixmaps \
    && ln -s /config/stelab-chatgpt-runtime/current/usr/share/pixmaps/chatgpt.png /usr/share/pixmaps/chatgpt.png \
    && ln -sf /config/scripts/start-agy.sh /usr/local/bin/agy \
    && test -x /usr/lib/xorg/Xorg \
    && command -v bashio && command -v xprop && command -v xterm \
    && command -v pcmanfm && command -v mousepad && command -v onboard \
    && command -v bwrap && command -v script && command -v runuser && command -v dpkg-deb \
    && python3 -c 'import aiohttp, Xlib' \
    && test -f /usr/share/novnc/vnc.html \
    && test -f /usr/share/novnc/core/rfb.js \
    && test -e /usr/lib/aarch64-linux-gnu/dri/v3d_dri.so \
    && chromium --version \
    && dpkg-query -W chromium libgl1-mesa-dri libegl-mesa0 > /etc/stelab-build-packages.txt
LABEL io.hass.name="STELAB Kiosk" \
      io.hass.description="Chromium and lightweight Debian desktop for HAOS" \
      io.hass.type="addon" io.hass.arch="aarch64" \
      io.hass.version="${BUILD_VERSION}" \
      org.opencontainers.image.source="https://github.com/HSTEP/stelab-kiosk"
CMD []
