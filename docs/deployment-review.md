# Integration and service deployment review

**Source review, not Windows/device certification.** Unreviewed candidate paths cannot execute.
The original catalog baseline is preserved; explicit package transitions pin separate immutable source commits.

Source baseline: `403ae0011f7f31be72e869d70bab90c698b2cb3e`. All 58 integration/service packages are covered.
Per-OS preference review: `5123f3466c88d467157effd49c7efc6f2f0c4894`; packaging and entrypoint SHA-256 inputs are in the JSON report.
Widgets are outside this runtime review. See [rollout notes](deployment-catalog-review.md).

See [upstream research and limits](backend-research.md) and its [citation ledger](backend-research.json).
OS preferences below are evidence-informed architectural choices, not execution grants.
Every package has an architectural target, including unfinished implementations.
Implementation status and remaining work stay separate from execution eligibility.
Existing Linux OCI execution remains unchanged even where native hardware ownership is the architectural target.
Undeclared target backends remain advisory; no execution backend is synthesized.

| Package | Linux | Windows | macOS | Current execution gate | Architecture rationale |
| --- | --- | --- | --- | --- | --- |
| official-usb-gps-integration | native | native | native | hardware-selection-required | The packaged Node service uses SerialPort; upstream SerialPort supports major desktop platforms, and the alternative Python source uses cross-platform pyserial. Native device ownership avoids a second container device/udev boundary. Evidence: https://serialport.io/docs/guide-platform-support/; https://pyserial.readthedocs.io/en/latest/pyserial.html. Inference/limits: docs/backend-research.json#official-piphi-network-gps-integration; not OS qualification. Prerequisites: selected-serial-adapter, serial-driver-ownership |
| piphi-android-adb-sidecar | docker | native | native | candidate-options | Android supplies Platform Tools for Windows, macOS and Linux; the PiPhi wrapper needs a separately pinned adb binary and private server/key state. Evidence: https://developer.android.com/tools/releases/platform-tools; https://pyinstaller.org/en/stable/operating-mode.html. Inference/limits: docs/backend-research.json#piphi-android-adb-sidecar; not OS qualification. Prerequisites: pinned-platform-tools, network-adb-authorization, private-adb-state |
| piphi-ble-gateway-sidecar | native | native | native | legacy-declarations-preserved | Bleak 2.0.0 documents Windows 10 build 16299+, Linux BlueZ 5.55+ and macOS 10.15+; these are versioned upstream minima, unlike latest Bleak 3.x Windows requirements. Evidence: https://raw.githubusercontent.com/hbldh/bleak/v2.0.0/docs/backends/index.rst; https://raw.githubusercontent.com/hbldh/bleak/v2.0.0/docs/backends/macos.rst. Inference/limits: docs/backend-research.json#piphi-ble-gateway-sidecar; not OS qualification. Prerequisites: selected-ble-adapter, qualified-ble-backend, gateway-owner-authentication |
| piphi-camera-stream | docker | native | native | candidate-options | go2rtc is a separate streaming engine with native binaries; this PiPhi parent is an HTTP control client, not the media engine. Evidence: https://raw.githubusercontent.com/AlexxIT/go2rtc/master/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-camera-stream; not OS qualification. Prerequisites: qualified-media-service, authenticated-media-bindings |
| piphi.service.matter-sidecar | docker | docker | native | candidate-options | Matter Server requires IPv6 link-local multicast/Thread routing and documents Linux/recent 64-bit macOS, not Windows/WSL. Its docs include stale Python wording and conflict with README Windows BLE hints, so npm portability is not Windows controller support. Evidence: https://raw.githubusercontent.com/matter-js/matterjs-server/main/docs/os_requirements.md; https://raw.githubusercontent.com/matter-js/matterjs-server/main/docs/docker.md. Inference/limits: docs/backend-research.json#piphi-matter-js-sidecar; not OS qualification. Prerequisites: matter-ipv6-routing, selected-commissioning-transport, durable-fabric-state |
| piphi-modbus-rtu-sidecar | native | native | native | hardware-selection-required | pyserial provides Windows, macOS and Linux serial backends. Native ownership removes USB forwarding and extra container device permission machinery. Evidence: https://pyserial.readthedocs.io/en/latest/pyserial.html; https://docs.docker.com/desktop/features/usbip/. Inference/limits: docs/backend-research.json#piphi-modbus-rtu-sidecar; not OS qualification. Prerequisites: selected-serial-adapter, exclusive-serial-lease, signed-profile-policy |
| piphi.service.mqtt-broker | docker | docker | native | reviewed-options | Docker remains the default MQTT deployment; Windows x64 native is an explicit Docker-free option. Managed native source implements private state, TLS/principal ACLs, fresh health and owned crash recovery. Source evidence does not qualify signing, release admission or Docker Desktop execution; macOS remains unqualified. Prerequisites: broker-principal-acls, broker-tls-policy, durable-broker-state |
| piphi-network-433mhz | docker | native | native | candidate-options | rtl_433 supplies decoding and SDR access separately; the PiPhi parent consumes bridge data and need not own USB. Evidence: https://raw.githubusercontent.com/merbanan/rtl_433/master/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-433mhz; not OS qualification. Prerequisites: qualified-rtl433-bridge, authenticated-rtl433-ingress |
| airthings-consumer-cloud-api | docker | native | native | legacy-declarations-preserved | Airthings documents a Consumer API for retrieving device data; this package polls cloud HTTP rather than using a local Bluetooth driver. Evidence: https://help.airthings.com/en/articles/4510990-integrations-airthings-api; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-airthings; not OS qualification. Prerequisites: owner-scoped-oauth, provider-quota-recovery |
| piphi-network-android-tv | docker | native | native | candidate-options | androidtvremote2 documents Remote v2 without requiring ADB; Android Platform Tools are separately available for each host OS. Evidence: https://raw.githubusercontent.com/tronikos/androidtvremote2/main/README.md; https://developer.android.com/tools/releases/platform-tools. Inference/limits: docs/backend-research.json#piphi-network-android-tv; not OS qualification. Prerequisites: selected-tv-transport, conditional-adb-provisioning |
| aqara-open-api | docker | native | native | legacy-declarations-preserved | Aqara exposes cloud development services; the pinned PiPhi implementation uses HTTP rather than Aqara device USB or host radio APIs. Evidence: https://opendoc.aqara.com/en/docs/CloudDevelopment/QuickStart/Introduction.html; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-aqara; not OS qualification. Prerequisites: scoped-cloud-credentials, authenticated-provider-callbacks |
| atmotube-pro-ble | native | native | native | hardware-selection-required | The actual pinned TinyGo Bluetooth v0.14.0 documents BlueZ on Linux, WinRT on Windows and CoreBluetooth on macOS; native desktop backends already exist upstream. Evidence: https://raw.githubusercontent.com/tinygo-org/bluetooth/v0.14.0/README.md; https://docs.docker.com/desktop/features/usbip/. Inference/limits: docs/backend-research.json#piphi-network-atmotube; not OS qualification. Prerequisites: selected-ble-adapter, qualified-ble-backend |
| awair-element-local-api | docker | native | native | candidate-options | This implementation is a small HTTP LAN worker. Awair's official Local API page was located but snapshot retrieval was forbidden; deployment inference relies on the pinned HTTP source, not an invented upstream OS guarantee. Evidence: https://www.python-httpx.org/; https://pyinstaller.org/en/stable/operating-mode.html. Inference/limits: docs/backend-research.json#piphi-network-awair-element; not OS qualification. Prerequisites: package-specific-native-contract, selected-lan-target |
| piphi-network-bacnet | docker | native | native | candidate-options | BACpypes3 0.0.110 is an asyncio Python BACnet application/network library. BACnet/IP broadcast/interface behavior requires more than a generic forwarded TCP port. Evidence: https://pypi.org/pypi/bacpypes3/0.0.110/json; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-bacnet; not OS qualification. Prerequisites: selected-network-interface, bacnet-udp-routing |
| piphi-network-bambu-lab | docker | native | native | candidate-options | Bambu documents Developer Mode opening MQTT, livestream and FTP; this PiPhi worker uses MQTT/TLS monitoring, not printer drivers on the host. Evidence: https://wiki.bambulab.com/en/knowledge-sharing/enable-developer-mode; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-bambu-lab; not OS qualification. Prerequisites: developer-mode-consent, device-certificate-identity |
| piphi-network-bermuda-presence | docker | native | native | candidate-options | Upstream Bermuda is a Home Assistant integration using distributed Bluetooth proxies. This PiPhi package consumes a gateway and is not a standalone replacement for that upstream host environment. Evidence: https://raw.githubusercontent.com/agittins/bermuda/main/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-bermuda-presence; not OS qualification. Prerequisites: explicit-ble-gateway, gateway-owner-authentication, gateway-dependency-contract |
| piphi-network-daikin-onecta | docker | native | native | candidate-options | Daikin's developer portal exposes HVAC cloud API integration; PiPhi implements an OAuth HTTP client, without a host-specific device stack. Evidence: https://www.daikin.eu/en_us/product-group/control-systems/daikin-developer-portal.html; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-daikin-onecta; not OS qualification. Prerequisites: owner-scoped-oauth, explicit-control-policy |
| piphi-network-dyson | docker | native | native | implementation-blocked | Community libdyson-neon demonstrates a Python provider approach, not an official Dyson compatibility guarantee. PiPhi's provider transport is still missing. Evidence: https://raw.githubusercontent.com/libdyson-wg/libdyson-neon/main/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-dyson; not OS qualification. Prerequisites: functional-provider-transport |
| piphi-network-huawei-solar | docker | native | native | candidate-options | The Modbus specification separates network TCP messaging from serial transport; this PiPhi worker uses read-only Modbus TCP, not a USB adapter. Evidence: https://www.modbus.org/modbus-specifications; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-huawei-solar; not OS qualification. Prerequisites: selected-modbus-tcp-target |
| piphi-network-i2c | native | native | native | implementation-blocked | Linux documents /dev/i2c-N userspace interfaces. Adafruit documents MCP2221 I2C on Windows/macOS/Linux. PyFtdi requires libusb and explicitly does not officially test/support Windows. Evidence: https://docs.kernel.org/i2c/dev-interface.html; https://learn.adafruit.com/circuitpython-libraries-on-any-computer-with-mcp2221. Inference/limits: docs/backend-research.json#piphi-network-i2c; not OS qualification. Prerequisites: implemented-physical-i2c-backend |
| piphi-network-ipp | docker | native | native | candidate-options | aioipp 0.20.0 describes an asynchronous IPP/IPPS monitoring client, retains the pyipp import namespace and requires its own Python runtime baseline; it is not an OS printer driver. Evidence: https://pypi.org/pypi/aioipp/0.20.0/json; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-ipp; not OS qualification. Prerequisites: selected-printer-transport, printer-tls-policy |
| piphi-network-kaiterra-api | docker | native | native | candidate-options | Kaiterra publishes HTTPS device/history API endpoints; this is a configured cloud poller, not a native sensor driver. Evidence: https://dev.kaiterra.com/; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-kaiterra-api; not OS qualification. Prerequisites: scoped-cloud-credentials, provider-freshness |
| piphi-network-knx | docker | native | native | candidate-options | XKNX documents asyncio KNX/IP routing, tunneling and secure communication; host interface and multicast behavior matter more than container image availability. Evidence: https://xknx.io/; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-knx; not OS qualification. Prerequisites: selected-knx-tunnel, knx-key-ownership, explicit-control-policy |
| piphi-network-llm-vision | docker | docker | docker | implementation-blocked | Ollama documents different native macOS Apple GPU and Docker GPU paths; this is only an example optional engine, not a selected PiPhi dependency. The missing PiPhi broker can remain CPU/explicit-provider containerized. Evidence: https://docs.ollama.com/docker; https://docs.ollama.com/macos.md. Inference/limits: docs/backend-research.json#piphi-network-llm-vision; not OS qualification. Prerequisites: implemented-consented-media-pipeline |
| piphi-network-matter-integration | docker | native | native | candidate-options | The PiPhi Node parent is a separate HTTP client of its controller service; upstream Matter server host restrictions belong to the controller, not this parent. Evidence: https://raw.githubusercontent.com/matter-js/matterjs-server/main/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-matter; not OS qualification. Prerequisites: qualified-matter-controller, authenticated-controller-bindings |
| piphi-network-met-no | docker | native | native | candidate-options | PiPhi's forecast worker is an HTTP client with IANA timezone resources. MET's terms were readable through the research fetcher, but the Python snapshot collector failed certificate verification; no TLS bypass was used. Evidence: https://www.python-httpx.org/; https://docs.python.org/3/library/zoneinfo.html. Inference/limits: docs/backend-research.json#piphi-network-met-no; not OS qualification. Prerequisites: provider-user-agent, provider-cache-policy, location-privacy |
| piphi-network-midea-ac-lan | docker | native | native | candidate-options | msmart-ng documents local operation without internet for device control. Native desktop LAN routing avoids an unnecessary Linux VM boundary. Evidence: https://raw.githubusercontent.com/mill1000/midea-msmart/master/README.md; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-midea-ac-lan; not OS qualification. Prerequisites: selected-lan-transport, explicit-control-policy |
| piphi-network-mikrotik-router | docker | native | native | candidate-options | RouterOS REST exposes resource-oriented HTTP(S) URLs to ordinary HTTP clients; it does not require running RouterOS on the worker OS. Evidence: https://help.mikrotik.com/docs/spaces/ROS/pages/47579162/REST+API; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-mikrotik-router; not OS qualification. Prerequisites: router-credential-scope, selected-lan-target, explicit-control-policy |
| piphi-network-modbus | docker | native | native | candidate-options | Modbus TCP and serial RTU are distinct transports; this network parent can run independently of the serial-owning companion. Evidence: https://www.modbus.org/modbus-specifications; https://pyserial.readthedocs.io/en/latest/pyserial.html. Inference/limits: docs/backend-research.json#piphi-network-modbus; not OS qualification. Prerequisites: selected-modbus-transport, signed-profile-policy, conditional-serial-provisioning |
| piphi-network-nut | docker | native | native | candidate-options | NUT separates server/driver and monitoring responsibilities; this PiPhi package reads a network upsd service rather than owning a local UPS USB driver. Evidence: https://networkupstools.org/docs/user-manual.chunked/ar01s02.html; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-nut; not OS qualification. Prerequisites: selected-upsd-endpoint, upsd-tls-policy |
| piphi-network-octopus-energy | docker | native | native | candidate-options | Octopus publishes product, tariff and consumption REST endpoints; public products and authenticated account resources have different access rules. Evidence: https://developer.oegb-kraken.energy/guides/rest/api-endpoints/; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-octopus-energy; not OS qualification. Prerequisites: provider-cache-policy, tariff-persistence |
| piphi-network-openepaperlink | docker | native | native | candidate-options | OpenEPaperLink uses an access point with its own firmware; PiPhi is an HTTP consumer of that AP, not an ESP32 firmware build/flash tool. Evidence: https://raw.githubusercontent.com/OpenEPaperLink/OpenEPaperLink/master/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-openepaperlink; not OS qualification. Prerequisites: selected-lan-target, identifier-privacy |
| piphi-network-passive-ble-monitor | docker | native | native | candidate-options | BTHome describes Bluetooth advertising payloads; this PiPhi parent consumes authenticated gateway packets rather than scanning the host radio. Evidence: https://bthome.io/format/; https://raw.githubusercontent.com/hbldh/bleak/v2.0.0/docs/backends/index.rst. Inference/limits: docs/backend-research.json#piphi-network-passive-ble-monitor; not OS qualification. Prerequisites: qualified-ble-gateway, authenticated-gateway-bindings |
| piphi-network-pfsense | docker | native | native | candidate-options | pfREST is an unofficial REST/GraphQL package installed on pfSense; PiPhi is a remote API consumer, not a local firewall service. Evidence: https://pfrest.org/; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-pfsense; not OS qualification. Prerequisites: firewall-credential-scope, explicit-control-policy |
| piphi-network-plex | docker | native | native | candidate-options | Plex documents token-authenticated server requests; this PiPhi HTTP/XML client does not run Plex Media Server or transcode media. Evidence: https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-plex; not OS qualification. Prerequisites: media-account-consent, authenticated-media-bindings |
| piphi-network-reolink | docker | native | native | candidate-options | reolink-aio is a Python client for camera communication; this PiPhi package monitors cameras rather than packaging a codec/recording service. Evidence: https://raw.githubusercontent.com/starkillerOG/reolink_aio/main/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-reolink; not OS qualification. Prerequisites: selected-camera-target, camera-credential-scope |
| piphi-network-sense | docker | native | native | candidate-options | The actual allowed sense-energy 0.14.3 package explicitly describes an unofficial Sense API, with web requests and realtime data access. Evidence: https://pypi.org/pypi/sense-energy/0.14.3/json; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-sense; not OS qualification. Prerequisites: cloud-account-consent, mfa-session-recovery |
| piphi-network-shelly | docker | native | native | candidate-options | Shelly Gen2+ documents network APIs; PiPhi's aioshelly/zeroconf stack uses LAN discovery and sessions rather than requiring a Linux hardware driver. Evidence: https://shelly-api-docs.shelly.cloud/gen2/; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-shelly; not OS qualification. Prerequisites: selected-lan-transport, explicit-control-policy |
| piphi-network-solaredge | docker | native | native | candidate-options | PiPhi source implements Site Access OAuth HTTP. The current vendor documentation landing page is a JavaScript shell in the snapshot, so it is not treated as independently verified endpoint documentation. Evidence: https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-solaredge; not OS qualification. Prerequisites: owner-scoped-oauth, authenticated-provider-callbacks |
| piphi-network-sonoff-lan | docker | native | native | candidate-options | ITEAD publishes DIY Mode LAN API documentation and firmware-specific setup differences; it is not a generic SDK for every Sonoff product. Evidence: https://raw.githubusercontent.com/itead/Sonoff_Devices_DIY_Tools/master/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-sonoff-lan; not OS qualification. Prerequisites: selected-diy-mode-device, trusted-local-network |
| piphi-network-spi | native | native | native | implementation-blocked | Linux documents spidev userspace SPI; USB-to-SPI via PyFtdi needs native libusb and its Windows support is explicitly untested/unofficial. Evidence: https://docs.kernel.org/spi/spidev.html; https://eblot.github.io/pyftdi/installation.html. Inference/limits: docs/backend-research.json#piphi-network-spi; not OS qualification. Prerequisites: implemented-physical-spi-backend |
| piphi-network-steam | docker | native | native | legacy-declarations-preserved | Steam exposes an HTTP Web API callable from applications able to make HTTP requests; this integration does not execute games. Evidence: https://partner.steamgames.com/doc/webapi_overview; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-steam; not OS qualification. Prerequisites: scoped-api-key, selected-account-privacy |
| piphi-network-tapo-cameras | docker | native | native | candidate-options | python-kasa is a community, non-TPLink-endorsed device client with broadcast discovery; the PiPhi camera package uses it for monitoring, not playback. Evidence: https://python-kasa.readthedocs.io/en/latest/; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-tapo-cameras; not OS qualification. Prerequisites: selected-camera-target, camera-credential-scope |
| piphi-network-tesla-ev | docker | native | native | legacy-declarations-preserved | Tesla Fleet API is a customer-authorized data/command service. Network HTTP access does not require a local vehicle driver or container. Evidence: https://developer.tesla.com/docs/fleet-api/getting-started/what-is-fleet-api; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-tesla-ev; not OS qualification. Prerequisites: fleet-token-scope, explicit-wake-policy |
| lg-thinq-connect-api | docker | native | native | legacy-declarations-preserved | LG's thinqconnect Python SDK wraps the LG ThinQ Open API; the package's native dependencies still need per-OS bundling. Evidence: https://raw.githubusercontent.com/thinq-connect/pythinqconnect/main/README.md; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-thinqconnect; not OS qualification. Prerequisites: cloud-account-consent, appliance-mapping-evidence |
| tp-link-kasa-local-api | docker | native | native | legacy-declarations-preserved | python-kasa provides LAN discovery and control; its CLI documents broadcast/interface selection. IANA timezone data must be bundled where the OS lacks it. Evidence: https://python-kasa.readthedocs.io/en/latest/; https://docs.python.org/3/library/zoneinfo.html. Inference/limits: docs/backend-research.json#piphi-network-tp-link; not OS qualification. Prerequisites: selected-lan-transport, explicit-control-policy |
| piphi-network-tuya | docker | native | native | candidate-options | TinyTuya provides Python local Tuya device communication and discovery; this transport benefits from direct desktop LAN routing. Evidence: https://raw.githubusercontent.com/jasonacox/tinytuya/master/README.md; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-tuya; not OS qualification. Prerequisites: selected-local-protocol, model-specific-evidence, explicit-control-policy |
| piphi-network-washdata | docker | native | native | candidate-options | This is a PiPhi-owned Core-authorized telemetry consumer; there is no independent appliance driver upstream to install. FastAPI/HTTP deployment documentation supports either process or container packaging. Evidence: https://fastapi.tiangolo.com/deployment/docker/; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-washdata; not OS qualification. Prerequisites: source-telemetry-authority, upstream-freshness |
| piphi-network-waste-collection | docker | native | native | candidate-options | The manual-calendar implementation needs timezone resources, not hardware. Python documents that Windows commonly lacks the IANA database and recommends tzdata for cross-platform use. Evidence: https://docs.python.org/3/library/zoneinfo.html; https://pyinstaller.org/en/stable/operating-mode.html. Inference/limits: docs/backend-research.json#piphi-network-waste-collection; not OS qualification. Prerequisites: calendar-onboarding-contract, manual-source-truthfulness, timezone-data |
| piphi-network-weatherxm | docker | native | native | candidate-options | WeatherXM now documents D1 local REST/mDNS paths, but PiPhi's current experimental implementation is a cloud HTTP client. That newer local API must not be substituted silently. Evidence: https://weatherxm.com/open/; https://www.python-httpx.org/. Inference/limits: docs/backend-research.json#piphi-network-weatherxm; not OS qualification. Prerequisites: cloud-account-consent, unofficial-api-policy |
| piphi-network-wled | docker | native | native | candidate-options | WLED publishes a JSON HTTP API and related WebSocket libraries; this is a network client, not a host LED or GPU driver. Evidence: https://kno.wled.ge/interfaces/json-api/; https://docs.docker.com/engine/network/drivers/host/. Inference/limits: docs/backend-research.json#piphi-network-wled; not OS qualification. Prerequisites: selected-lan-transport, explicit-control-policy |
| piphi-network-zigbee | docker | native | native | legacy-declarations-preserved | Zigbee2MQTT and Mosquitto are separately deployable services; the PiPhi parent consumes MQTT/HTTP and does not own the coordinator. Evidence: https://www.zigbee2mqtt.io/guide/installation/; https://mosquitto.org/download/. Inference/limits: docs/backend-research.json#piphi-network-zigbee; not OS qualification. Prerequisites: qualified-zigbee2mqtt-chain, authenticated-mqtt-bindings |
| piphi.service.zigbee2mqtt-sidecar | docker | native | native | legacy-declarations-preserved | Zigbee2MQTT explicitly documents native Windows installation and coordinator COM ports; its Node runtime is portable, while macOS native installation is an architectural inference requiring addon qualification. Evidence: https://www.zigbee2mqtt.io/guide/installation/; https://www.zigbee2mqtt.io/guide/installation/05_windows.html. Inference/limits: docs/backend-research.json#piphi-network-zigbee2mqtt; not OS qualification. Prerequisites: selected-coordinator-access, authenticated-mqtt-bindings, single-lifecycle-authority |
| piphi-network-zwave | docker | native | native | candidate-options | Z-Wave JS is a separate Node controller library; the PiPhi Python parent consumes its service and does not open the serial controller. Evidence: https://raw.githubusercontent.com/zwave-js/node-zwave-js/master/docs/getting-started/quickstart.md; https://serialport.io/docs/guide-platform-support/. Inference/limits: docs/backend-research.json#piphi-network-zwave; not OS qualification. Prerequisites: qualified-zwave-controller, authenticated-controller-bindings |
| piphi.service.rtl433-bridge | native | native | native | candidate-options | rtl_433 documents portable C builds on Linux/macOS/Windows and macOS Homebrew; direct native SDR access avoids VM USB forwarding on desktops and container device mapping on Linux. Evidence: https://raw.githubusercontent.com/merbanan/rtl_433/master/README.md; https://docs.docker.com/desktop/features/usbip/. Inference/limits: docs/backend-research.json#piphi-rtl433-bridge; not OS qualification. Prerequisites: selected-sdr-access, exclusive-receiver-ownership, receiver-reconnect, authenticated-rtl433-ingress |
| piphi.service.webrtc-sidecar | docker | native | native | candidate-options | go2rtc publishes Windows, Intel/Apple Silicon macOS and Linux binaries; FFmpeg is separately required for transcoding and preinstalled in upstream containers. Evidence: https://raw.githubusercontent.com/AlexxIT/go2rtc/master/README.md; https://raw.githubusercontent.com/AlexxIT/go2rtc/master/internal/ffmpeg/README.md. Inference/limits: docs/backend-research.json#piphi-webrtc-sidecar; not OS qualification. Prerequisites: media-codec-licenses, media-udp-routing, authenticated-media-bindings |
| piphi.service.wyze-camera-bridge | docker | docker | docker | candidate-options | Upstream docker-wyze-bridge distributes a multi-component container stack and documents x64/modern ARM including Apple Silicon, plus Docker Desktop networking caveats. Evidence: https://raw.githubusercontent.com/mrlt8/docker-wyze-bridge/main/README.md; https://docs.docker.com/desktop/features/networking/. Inference/limits: docs/backend-research.json#piphi-wyze-camera-service; not OS qualification. Prerequisites: upstream-container-contract, media-account-consent, media-codec-licenses |
| piphi-zwave-js-sidecar | native | native | native | hardware-selection-required | Z-Wave JS runs as a Node library with serial access; SerialPort supports the major host platforms. Native serial ownership avoids a device-forwarding/container boundary. Evidence: https://raw.githubusercontent.com/zwave-js/node-zwave-js/master/docs/getting-started/quickstart.md; https://serialport.io/docs/guide-platform-support/. Inference/limits: docs/backend-research.json#piphi-zwave-js-sidecar; not OS qualification. Prerequisites: selected-serial-controller, controller-key-ownership, durable-controller-state |

## Architectural targets not yet declared for execution

These retain the existing operational preference; implementing the target requires a separate reviewed backend declaration.

- **official-piphi-network-gps-integration / linux**: architectural `native`, existing operational `docker`.
- **piphi-modbus-rtu-sidecar / linux**: architectural `native`, existing operational `docker`.
- **piphi-network-atmotube / linux**: architectural `native`, existing operational `docker`.
- **piphi-rtl433-bridge / linux**: architectural `native`, existing operational `docker`.
- **piphi-rtl433-bridge / windows**: architectural `native`, existing operational `docker`.
- **piphi-zwave-js-sidecar / linux**: architectural `native`, existing operational `docker`.

## Cross-platform implementation plans

These plans recommend a direction; they do not enable a backend or remove quarantine.

### official-usb-gps-integration

- **linux / native** — `source-present`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding.
  - Package the actual selected implementation and its native addons; do not silently substitute the Python source for the Node container entrypoint.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Package the actual selected implementation and its native addons; do not silently substitute the Python source for the Node container entrypoint.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Package the actual selected implementation and its native addons; do not silently substitute the Python source for the Node container entrypoint.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-android-adb-sidecar

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Bundle approved binaries/licenses and qualify network pairing, authorization, process shutdown and port ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Bundle approved binaries/licenses and qualify network pairing, authorization, process shutdown and port ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle approved binaries/licenses and qualify network pairing, authorization, process shutdown and port ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-ble-gateway-sidecar

- **linux / native** — `source-present`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding.
  - PiPhi needs macOS UUID identities, Bluetooth consent and scan-mode work: CoreBluetooth does not support passive scanning. Preserve selected-adapter and encrypted BTHome semantics.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - PiPhi needs macOS UUID identities, Bluetooth consent and scan-mode work: CoreBluetooth does not support passive scanning. Preserve selected-adapter and encrypted BTHome semantics.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - PiPhi needs macOS UUID identities, Bluetooth consent and scan-mode work: CoreBluetooth does not support passive scanning. Preserve selected-adapter and encrypted BTHome semantics.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-camera-stream

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify authenticated parent-to-service bindings and private stream identifiers.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify authenticated parent-to-service bindings and private stream identifiers.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify authenticated parent-to-service bindings and private stream identifiers.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi.service.matter-sidecar

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Prefer Linux host-network containers; investigate native macOS on both architectures (upstream development guidance is arm64/macOS 14+). Windows target means a separately qualified bridged Linux VM/host, not ordinary Docker Desktop host mode; no working local Windows path is claimed.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / docker** — `not-implemented`: Plan a controller on a separately qualified Linux host or bridged Linux VM on the device LAN. Windows/WSL and ordinary Docker Desktop host mode are not established Matter controller paths.
  - Prefer Linux host-network containers; investigate native macOS on both architectures (upstream development guidance is arm64/macOS 14+). Windows target means a separately qualified bridged Linux VM/host, not ordinary Docker Desktop host mode; no working local Windows path is claimed.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Prefer Linux host-network containers; investigate native macOS on both architectures (upstream development guidance is arm64/macOS 14+). Windows target means a separately qualified bridged Linux VM/host, not ordinary Docker Desktop host mode; no working local Windows path is claimed.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-modbus-rtu-sidecar

- **linux / native** — `source-present`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding.
  - Qualify exact serial identity, exclusive lease, profiles, bounded operations and reconnect before hardware use.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify exact serial identity, exclusive lease, profiles, bounded operations and reconnect before hardware use.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify exact serial identity, exclusive lease, profiles, bounded operations and reconnect before hardware use.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi.service.mqtt-broker

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Bundle a pinned broker/OpenSSL and PiPhi config-generator process; private ACL/TLS/state and service lifecycle remain unimplemented for native desktops. Keep Linux container isolation for the network daemon.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / docker** — `source-present`: Default to an approved Linux-container engine; offer Windows x64 managed native only when explicitly selected and admitted by a compatible local Chief.
  - Publish a publisher-bound signed native artifact with real SBOM/provenance and verify normal Core artifact discovery/admission.
  - Run focused Docker Desktop private-mount and host/container-routing checks on an approved Linux-container engine; Core enforces live engine/provider/artifact prerequisites, not manual qualification flags.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle a pinned broker/OpenSSL and PiPhi config-generator process; private ACL/TLS/state and service lifecycle remain unimplemented for native desktops. Keep Linux container isolation for the network daemon.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-433mhz

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Preserve authenticated packet routing and independent decoder ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Preserve authenticated packet routing and independent decoder ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Preserve authenticated packet routing and independent decoder ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### airthings-consumer-cloud-api

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Consumer API access, OAuth refresh and the legacy proxy transition remain unqualified.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Consumer API access, OAuth refresh and the legacy proxy transition remain unqualified.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Consumer API access, OAuth refresh and the legacy proxy transition remain unqualified.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-android-tv

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - PiPhi still declares its ADB companion required; implement conditional provisioning separately, without deleting that dependency here.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - PiPhi still declares its ADB companion required; implement conditional provisioning separately, without deleting that dependency here.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - PiPhi still declares its ADB companion required; implement conditional provisioning separately, without deleting that dependency here.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### aqara-open-api

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Validate cloud-region authentication, callback reachability and protected tokens.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Validate cloud-region authentication, callback reachability and protected tokens.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Validate cloud-region authentication, callback reachability and protected tokens.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### atmotube-pro-ble

- **linux / native** — `source-present`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding.
  - Qualify adapter ownership and least-privilege D-Bus access.
  - Verify device identity, reconnect and freshness against approved hardware.
  - Audit PiPhi address assumptions, UUID identity and platform builds; macOS compilation requires macOS/Xcode. Upstream backend existence is not app qualification.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding. Native host BLE client using a reviewed Windows backend, not a radio passed through a Linux VM.
  - Audit or implement Windows BLE and native dependency packaging.
  - Replace Linux-only adapter/address assumptions with platform-neutral identity mapping.
  - Add scan/connect/disconnect fixtures before consented adapter tests.
  - Audit PiPhi address assumptions, UUID identity and platform builds; macOS compilation requires macOS/Xcode. Upstream backend existence is not app qualification.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding. Native CoreBluetooth-backed client with peripheral UUID identities and explicit Bluetooth consent.
  - Audit or implement the BLE backend for Intel and Apple Silicon.
  - Handle CoreBluetooth UUIDs rather than assuming Linux MAC addresses.
  - Test permission denial, reconnect and sleep/wake; qualify signed packaging separately.
  - Audit PiPhi address assumptions, UUID identity and platform builds; macOS compilation requires macOS/Xcode. Upstream backend existence is not app qualification.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### awair-element-local-api

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep LAN destination restrictions and separate Mac builds/admission; the Windows pilot does not establish macOS compatibility.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep LAN destination restrictions and separate Mac builds/admission; the Windows pilot does not establish macOS compatibility.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep LAN destination restrictions and separate Mac builds/admission; the Windows pilot does not establish macOS compatibility.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-bacnet

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify selected CIDR/interface, UDP discovery and BBMD behavior; Docker Desktop host networking is layer 4 only.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify selected CIDR/interface, UDP discovery and BBMD behavior; Docker Desktop host networking is layer 4 only.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify selected CIDR/interface, UDP discovery and BBMD behavior; Docker Desktop host networking is layer 4 only.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-bambu-lab

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Developer Mode is an explicit owner/security decision; do not enable it, disable TLS verification or assume model-wide coverage.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Developer Mode is an explicit owner/security decision; do not enable it, disable TLS verification or assume model-wide coverage.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Developer Mode is an explicit owner/security decision; do not enable it, disable TLS verification or assume model-wide coverage.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-bermuda-presence

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Resolve managed-versus-remote gateway ownership; recommending a native HTTP consumer does not promise native Bermuda deployment.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Resolve managed-versus-remote gateway ownership; recommending a native HTTP consumer does not promise native Bermuda deployment.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Resolve managed-versus-remote gateway ownership; recommending a native HTTP consumer does not promise native Bermuda deployment.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-daikin-onecta

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Verify API subscription/scope, callback binding and refresh-token protection before live use.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Verify API subscription/scope, callback binding and refresh-token protection before live use.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Verify API subscription/scope, callback binding and refresh-token protection before live use.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-dyson

- **linux / docker** — `not-implemented`: Prefer the pinned Linux container stack with least-privilege access and durable private state. Preserve the existing implementation block. Containerized network client with private credentials/state and no host-device passthrough.
  - Implement verified provider transport and device identity.
  - Add authentication, session recovery and read-only protocol fixtures.
  - Qualify lifecycle and explicit command authority before removing the implementation block.
  - Select and implement a reviewed transport, authentication and fixtures on all OSes before removing the implementation block.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding. Preserve the existing implementation block. Native worker reusing the shared network transport, not a separate Windows provider.
  - Implement the shared provider transport and protected credential persistence.
  - Package dependencies and qualify TLS, lifecycle and recovery.
  - Keep device writes separately gated.
  - Select and implement a reviewed transport, authentication and fixtures on all OSes before removing the implementation block.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding. Preserve the existing implementation block. Native worker reusing the shared network transport on both Mac architectures.
  - Implement provider transport and protected per-user state.
  - Build for Intel/Apple Silicon and test TLS, lifecycle and sleep/wake.
  - Qualify Developer ID/Gatekeeper admission and explicit control authority.
  - Select and implement a reviewed transport, authentication and fixtures on all OSes before removing the implementation block.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-huawei-solar

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep configured endpoint/unit and bounded register reads; no OS preference grants inverter write authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep configured endpoint/unit and bounded register reads; no OS preference grants inverter write authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep configured endpoint/unit and bounded register reads; no OS preference grants inverter write authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-i2c

- **linux / native** — `not-implemented`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding. Preserve the existing implementation block. Native owner of one selected I2C node with governed permissions; Core must not require root.
  - Implement exact-node selection, permission preflight and exclusive ownership.
  - Implement bounded model-specific reads without generic register writes.
  - Add bus/permission fixtures before approved physical tests.
  - Implement exact-node Linux ownership or a specifically reviewed USB bridge; prefer the documented MCP2221 path for Windows, not an assumed supported FT232H stack.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding. Preserve the existing implementation block. Native selected USB-to-I2C bridge backend, such as a separately reviewed MCP2221A/FT232H path; no assumed motherboard bus.
  - Implement an explicit bridge protocol and supported driver stack.
  - Enforce opaque device identity, exclusive leases and bounded sensor operations.
  - Qualify selected models, driver permissions and disconnect recovery.
  - Implement exact-node Linux ownership or a specifically reviewed USB bridge; prefer the documented MCP2221 path for Windows, not an assumed supported FT232H stack.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding. Preserve the existing implementation block. Native selected USB-to-I2C bridge; do not assume access to a Mac internal I2C bus.
  - Implement bridge selection and permission/ownership preflight.
  - Package required host libraries for Intel and Apple Silicon.
  - Qualify USB access, reconnect and signed-worker admission with selected hardware.
  - Implement exact-node Linux ownership or a specifically reviewed USB bridge; prefer the documented MCP2221 path for Windows, not an assumed supported FT232H stack.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-ipp

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Retain Python 3.14 packaging, certificate/printer identity and mDNS qualification; do not install pyipp alongside aioipp.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Retain Python 3.14 packaging, certificate/printer identity and mDNS qualification; do not install pyipp alongside aioipp.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Retain Python 3.14 packaging, certificate/printer identity and mDNS qualification; do not install pyipp alongside aioipp.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-kaiterra-api

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Protect API keys and validate regional endpoints, rate limits and stale data.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Protect API keys and validate regional endpoints, rate limits and stale data.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Protect API keys and validate regional endpoints, rate limits and stale data.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-knx

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify routing versus tunneling, interface selection, keys and bounded write ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify routing versus tunneling, interface selection, keys and bounded write ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify routing versus tunneling, interface selection, keys and bounded write ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-llm-vision

- **linux / docker** — `not-implemented`: Prefer the pinned Linux container stack with least-privilege access and durable private state. Preserve the existing implementation block. Containerized bounded analysis broker with private state and explicit provider endpoints; optional model engines are independently owned.
  - Implement authenticated media ingestion, consent and provider credential isolation.
  - Implement bounded queues, cancellation, backpressure, results and retention deletion.
  - Qualify CPU/remote-provider operation first; GPU engines need independent device/driver contracts.
  - Implement consent/provider/queue/retention first. GPU engines need independently selected endpoints/lifecycle; Docker Desktop GPU support is not Metal passthrough and remote fallback must be explicit.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / docker** — `not-implemented`: Prefer the pinned Linux container stack with least-privilege access and durable private state. Use an explicitly approved architecture-matched Linux engine; qualify host/guest routing. Preserve the existing implementation block. Linux container broker under an approved engine; any native model engine uses an explicit authenticated endpoint.
  - Implement the shared consent/provider/queue/retention pipeline.
  - Qualify host-container routing, private storage and secret delivery.
  - Do not assume CUDA/DirectML availability or silently fall back to a remote provider.
  - Implement consent/provider/queue/retention first. GPU engines need independently selected endpoints/lifecycle; Docker Desktop GPU support is not Metal passthrough and remote fallback must be explicit.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / docker** — `not-implemented`: Prefer the pinned Linux container stack with least-privilege access and durable private state. Use an explicitly approved architecture-matched Linux engine; qualify host/guest routing. Preserve the existing implementation block. Architecture-matched container broker using CPU/explicit remote-provider operation; a Metal-native model engine would be a separate host service.
  - Implement the shared consent/provider/queue/retention pipeline.
  - Build/test Intel/Apple Silicon images and authenticated host-container bindings.
  - Do not assume Docker exposes Metal; qualify any native engine's consent and lifecycle separately.
  - Implement consent/provider/queue/retention first. GPU engines need independently selected endpoints/lifecycle; Docker Desktop GPU support is not Metal passthrough and remote fallback must be explicit.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-matter-integration

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Package the parent separately and preserve authenticated controller/fabric bindings.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Package the parent separately and preserve authenticated controller/fabric bindings.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Package the parent separately and preserve authenticated controller/fabric bindings.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-met-no

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Identifying User-Agent, response-header caching, coordinate privacy and human acceptance of provider terms remain required.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Identifying User-Agent, response-header caching, coordinate privacy and human acceptance of provider terms remain required.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Identifying User-Agent, response-header caching, coordinate privacy and human acceptance of provider terms remain required.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-midea-ac-lan

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Match the packaged SDK range, credentials/model and explicit climate-command authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Match the packaged SDK range, credentials/model and explicit climate-command authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Match the packaged SDK range, credentials/model and explicit climate-command authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-mikrotik-router

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Require selected router destinations, HTTPS validation and least-privilege monitoring credentials.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Require selected router destinations, HTTPS validation and least-privilege monitoring credentials.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Require selected router destinations, HTTPS validation and least-privilege monitoring credentials.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-modbus

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep the current required idle RTU declaration until conditional provisioning is implemented and qualified.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep the current required idle RTU declaration until conditional provisioning is implemented and qualified.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep the current required idle RTU declaration until conditional provisioning is implemented and qualified.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-nut

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Do not infer native UPS driver or host shutdown support from this network-client recommendation.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Do not infer native UPS driver or host shutdown support from this network-client recommendation.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Do not infer native UPS driver or host shutdown support from this network-client recommendation.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-octopus-energy

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep cache/pagination, timezone normalization and account key protection; documentation redirects do not authorize endpoint migration.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep cache/pagination, timezone normalization and account key protection; documentation redirects do not authorize endpoint migration.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep cache/pagination, timezone normalization and account key protection; documentation redirects do not authorize endpoint migration.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-openepaperlink

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify the AP HTTP contract and private tag identifiers; no firmware or hardware changes are authorized.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify the AP HTTP contract and private tag identifiers; no firmware or hardware changes are authorized.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify the AP HTTP contract and private tag identifiers; no firmware or hardware changes are authorized.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-passive-ble-monitor

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Scanner-service backend and encryption/identity fixtures remain independent of this HTTP parent.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Scanner-service backend and encryption/identity fixtures remain independent of this HTTP parent.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Scanner-service backend and encryption/identity fixtures remain independent of this HTTP parent.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-pfsense

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Match the actually configured API/version and retain monitoring-only credentials and separate write policy.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Match the actually configured API/version and retain monitoring-only credentials and separate write policy.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Match the actually configured API/version and retain monitoring-only credentials and separate write policy.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-plex

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Protect tokens, restrict server destinations and keep widget/media delegation separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Protect tokens, restrict server destinations and keep widget/media delegation separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Protect tokens, restrict server destinations and keep widget/media delegation separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-reolink

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Match pinned reolink-aio 0.23.1 and selected device permissions; streaming qualification is separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Match pinned reolink-aio 0.23.1 and selected device permissions; streaming qualification is separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Match pinned reolink-aio 0.23.1 and selected device permissions; streaming qualification is separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-sense

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep MFA/session recovery, refresh limits and native dependency packaging unqualified until tested; do not upgrade to 0.15 from research.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep MFA/session recovery, refresh limits and native dependency packaging unqualified until tested; do not upgrade to 0.15 from research.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep MFA/session recovery, refresh limits and native dependency packaging unqualified until tested; do not upgrade to 0.15 from research.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-shelly

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify generation-specific transports, mDNS interfaces and opt-in relay controls.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify generation-specific transports, mDNS interfaces and opt-in relay controls.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify generation-specific transports, mDNS interfaces and opt-in relay controls.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-solaredge

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Revalidate current vendor OAuth/access terms, callbacks and refresh persistence; backend preference does not validate API continuity.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Revalidate current vendor OAuth/access terms, callbacks and refresh persistence; backend preference does not validate API continuity.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Revalidate current vendor OAuth/access terms, callbacks and refresh persistence; backend preference does not validate API continuity.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-sonoff-lan

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep supported model/firmware bounds, selected LAN destinations and separately gated relay writes.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep supported model/firmware bounds, selected LAN destinations and separately gated relay writes.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep supported model/firmware bounds, selected LAN destinations and separately gated relay writes.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-spi

- **linux / native** — `not-implemented`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding. Preserve the existing implementation block. Native exact spidev/chip-select owner with explicit mode/clock limits and governed permissions.
  - Implement exact bus/chip-select identity and permission preflight.
  - Replace default-board selection with bounded sensor transactions and exclusive leases.
  - Add bus/permission fixtures before selected-hardware qualification.
  - Choose and qualify a real desktop bridge/driver on each OS. No internal desktop SPI bus or Windows FTDI compatibility is claimed.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding. Preserve the existing implementation block. Native selected USB-to-SPI bridge with explicit chip-select and bounded sensor transactions, not a generic raw bus API.
  - Implement and package a reviewed bridge driver/backend.
  - Enforce identity, ownership, mode and clock bounds.
  - Qualify selected sensors, driver permissions and disconnect recovery.
  - Choose and qualify a real desktop bridge/driver on each OS. No internal desktop SPI bus or Windows FTDI compatibility is claimed.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding. Preserve the existing implementation block. Native USB-to-SPI bridge on Intel/Apple Silicon; no assumed exposed internal SPI bus.
  - Implement explicit bridge selection and safe sensor transactions.
  - Package host libraries per architecture and qualify USB access.
  - Test reconnect, sleep/wake and signed lifecycle without arbitrary SPI writes.
  - Choose and qualify a real desktop bridge/driver on each OS. No internal desktop SPI bus or Windows FTDI compatibility is claimed.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-steam

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Protect API keys, respect visibility/rate policy and keep legacy proxy/widget migration separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Protect API keys, respect visibility/rate policy and keep legacy proxy/widget migration separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Protect API keys, respect visibility/rate policy and keep legacy proxy/widget migration separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-tapo-cameras

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify the pinned 0.10.x range and specific camera models/authentication; no streaming support is implied.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify the pinned 0.10.x range and specific camera models/authentication; no streaming support is implied.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify the pinned 0.10.x range and specific camera models/authentication; no streaming support is implied.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-tesla-ev

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep owner scopes, public-key/signed-command gaps, wake budgets and protected refresh state separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep owner scopes, public-key/signed-command gaps, wake budgets and protected refresh state separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep owner scopes, public-key/signed-command gaps, wake budgets and protected refresh state separate.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### lg-thinq-connect-api

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Match thinqconnect 1.0.14 and distinguish simulator fixtures from a qualified live account.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Match thinqconnect 1.0.14 and distinguish simulator fixtures from a qualified live account.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Match thinqconnect 1.0.14 and distinguish simulator fixtures from a qualified live account.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### tp-link-kasa-local-api

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Preserve legacy proxy behavior and device-specific write qualification; SDK portability is not a PiPhi compatibility result.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Preserve legacy proxy behavior and device-specific write qualification; SDK portability is not a PiPhi compatibility result.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Preserve legacy proxy behavior and device-specific write qualification; SDK portability is not a PiPhi compatibility result.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-tuya

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Preserve bounded SDK versions, protected local keys, supported models and gated control.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Preserve bounded SDK versions, protected local keys, supported models and gated control.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Preserve bounded SDK versions, protected local keys, supported models and gated control.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-washdata

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Verify Core authorization, telemetry freshness and persistence rather than inventing appliance or vendor compatibility.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Verify Core authorization, telemetry freshness and persistence rather than inventing appliance or vendor compatibility.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Verify Core authorization, telemetry freshness and persistence rather than inventing appliance or vendor compatibility.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-waste-collection

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Bundle timezone data; qualify schedule/history fixtures and signed process lifecycle independently on both Mac architectures.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Bundle timezone data; qualify schedule/history fixtures and signed process lifecycle independently on both Mac architectures.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle timezone data; qualify schedule/history fixtures and signed process lifecycle independently on both Mac architectures.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-weatherxm

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Revalidate provider access for the current cloud transport; retain experimental status and scope any future D1 implementation separately.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Revalidate provider access for the current cloud transport; retain experimental status and scope any future D1 implementation separately.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Revalidate provider access for the current cloud transport; retain experimental status and scope any future D1 implementation separately.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-wled

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Qualify discovery/interface selection and explicit lighting command authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Qualify discovery/interface selection and explicit lighting command authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Qualify discovery/interface selection and explicit lighting command authority.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-zigbee

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Preserve independent companion lifecycle, credentials and legacy proxy migration.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Preserve independent companion lifecycle, credentials and legacy proxy migration.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Preserve independent companion lifecycle, credentials and legacy proxy migration.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi.service.zigbee2mqtt-sidecar

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Bundle upstream Zigbee2MQTT, Node/native addons and MQTT independently from this Python wrapper; qualify coordinator drivers and durable state. Current docs deprecate 32-bit with April 2027 end of support.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Bundle upstream Zigbee2MQTT, Node/native addons and MQTT independently from this Python wrapper; qualify coordinator drivers and durable state. Current docs deprecate 32-bit with April 2027 end of support.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle upstream Zigbee2MQTT, Node/native addons and MQTT independently from this Python wrapper; qualify coordinator drivers and durable state. Current docs deprecate 32-bit with April 2027 end of support.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-network-zwave

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep parent packaging and authenticated service bindings independent of controller NVM/key ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Keep parent packaging and authenticated service bindings independent of controller NVM/key ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Keep parent packaging and authenticated service bindings independent of controller NVM/key ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi.service.rtl433-bridge

- **linux / native** — `source-present`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding.
  - Bundle a pinned decoder/librtlsdr or selected SoapySDR stack, licenses and host USB drivers. Lease one approved SDR; decoder portability does not qualify PiPhi bridge routing or hardware.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Bundle a pinned decoder/librtlsdr or selected SoapySDR stack, licenses and host USB drivers. Lease one approved SDR; decoder portability does not qualify PiPhi bridge routing or hardware.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle a pinned decoder/librtlsdr or selected SoapySDR stack, licenses and host USB drivers. Lease one approved SDR; decoder portability does not qualify PiPhi bridge routing or hardware.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi.service.webrtc-sidecar

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Bundle pinned go2rtc and approved FFmpeg/codecs/licenses with the PiPhi wrapper; qualify UDP/ICE, authenticated sessions and host process-tree lifecycle. Linux retains the packaged codec container.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Bundle pinned go2rtc and approved FFmpeg/codecs/licenses with the PiPhi wrapper; qualify UDP/ICE, authenticated sessions and host process-tree lifecycle. Linux retains the packaged codec container.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle pinned go2rtc and approved FFmpeg/codecs/licenses with the PiPhi wrapper; qualify UDP/ICE, authenticated sessions and host process-tree lifecycle. Linux retains the packaged codec container.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi.service.wyze-camera-bridge

- **linux / docker** — `source-present`: Prefer the pinned Linux container stack with least-privilege access and durable private state.
  - Keep Docker on each OS; qualify pinned image architectures, native TUTK/media dependencies, account/cloud restrictions, consent and authenticated ports rather than assuming the Python wrapper is standalone.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / docker** — `not-implemented`: Prefer the pinned Linux container stack with least-privilege access and durable private state. Use an explicitly approved architecture-matched Linux engine; qualify host/guest routing.
  - Keep Docker on each OS; qualify pinned image architectures, native TUTK/media dependencies, account/cloud restrictions, consent and authenticated ports rather than assuming the Python wrapper is standalone.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / docker** — `not-implemented`: Prefer the pinned Linux container stack with least-privilege access and durable private state. Use an explicitly approved architecture-matched Linux engine; qualify host/guest routing.
  - Keep Docker on each OS; qualify pinned image architectures, native TUTK/media dependencies, account/cloud restrictions, consent and authenticated ports rather than assuming the Python wrapper is standalone.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.

### piphi-zwave-js-sidecar

- **linux / native** — `source-present`: Prefer a governed Linux host process with scoped device/network access; no VM device forwarding.
  - Bundle the pinned Z-Wave JS 15.32.3/addons; qualify selected controller identity, NVM/network keys, reconnect and exclusive ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **windows / native** — `not-implemented`: Prefer a Windows host process with packaged native dependencies and private state; no VM device forwarding.
  - Bundle the pinned Z-Wave JS 15.32.3/addons; qualify selected controller identity, NVM/network keys, reconnect and exclusive ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.
- **macos / native** — `not-implemented`: Prefer separate Intel/Apple Silicon host builds with protected state and reviewed admission; no VM device forwarding.
  - Bundle the pinned Z-Wave JS 15.32.3/addons; qualify selected controller identity, NVM/network keys, reconnect and exclusive ownership.
  - Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.


## Reviewed source updates

- `apps/services/piphi-mqtt-broker/Dockerfile`: Update only the exact OpenSSL APK pin from 3.5.9-r1 to 3.5.10-r0 after Alpine dependency resolution rejected the removed/conflicting old package; no manifest, broker version, auth, service edge or runtime eligibility change. [CI evidence](https://github.com/PiPhi-io/piphi-apps/actions/runs/46954522420/job/143729591634).
  SHA-256 `eed386e7817cad084c7c8202e763c071995f18cbd88cb7e5cfb0557522f7dda5` → `1129cd986ee9e96fd09c3c2b7bb91cda38f379d666b16963ec117c7e8a632add`. Original baseline is retained.

## Pinned source references

- **official-usb-gps-integration**: [apps/integrations/official-piphi-network-gps-integration/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/official-piphi-network-gps-integration/README.md), [apps/integrations/official-piphi-network-gps-integration/package.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/official-piphi-network-gps-integration/package.json), [apps/integrations/official-piphi-network-gps-integration/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/official-piphi-network-gps-integration/piphi-app.json), [apps/integrations/official-piphi-network-gps-integration/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/official-piphi-network-gps-integration/pyproject.toml), [apps/integrations/official-piphi-network-gps-integration/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/official-piphi-network-gps-integration/src/manifest.json)
- **piphi-android-adb-sidecar**: [apps/services/piphi-android-adb-sidecar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-android-adb-sidecar/Dockerfile), [apps/services/piphi-android-adb-sidecar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-android-adb-sidecar/README.md), [apps/services/piphi-android-adb-sidecar/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-android-adb-sidecar/manifest.json), [apps/services/piphi-android-adb-sidecar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-android-adb-sidecar/piphi-app.json), [apps/services/piphi-android-adb-sidecar/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-android-adb-sidecar/pyproject.toml)
- **piphi-ble-gateway-sidecar**: [apps/services/piphi-ble-gateway-sidecar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-ble-gateway-sidecar/Dockerfile), [apps/services/piphi-ble-gateway-sidecar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-ble-gateway-sidecar/README.md), [apps/services/piphi-ble-gateway-sidecar/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-ble-gateway-sidecar/manifest.json), [apps/services/piphi-ble-gateway-sidecar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-ble-gateway-sidecar/piphi-app.json), [apps/services/piphi-ble-gateway-sidecar/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-ble-gateway-sidecar/pyproject.toml)
- **piphi-camera-stream**: [apps/integrations/piphi-camera-stream/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-camera-stream/Dockerfile), [apps/integrations/piphi-camera-stream/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-camera-stream/README.md), [apps/integrations/piphi-camera-stream/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-camera-stream/manifest.json), [apps/integrations/piphi-camera-stream/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-camera-stream/piphi-app.json), [apps/integrations/piphi-camera-stream/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-camera-stream/pyproject.toml)
- **piphi.service.matter-sidecar**: [apps/services/piphi-matter-js-sidecar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-matter-js-sidecar/Dockerfile), [apps/services/piphi-matter-js-sidecar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-matter-js-sidecar/README.md), [apps/services/piphi-matter-js-sidecar/package.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-matter-js-sidecar/package.json), [apps/services/piphi-matter-js-sidecar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-matter-js-sidecar/piphi-app.json), [apps/services/piphi-matter-js-sidecar/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-matter-js-sidecar/src/manifest.json)
- **piphi-modbus-rtu-sidecar**: [apps/services/piphi-modbus-rtu-sidecar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-modbus-rtu-sidecar/Dockerfile), [apps/services/piphi-modbus-rtu-sidecar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-modbus-rtu-sidecar/README.md), [apps/services/piphi-modbus-rtu-sidecar/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-modbus-rtu-sidecar/manifest.json), [apps/services/piphi-modbus-rtu-sidecar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-modbus-rtu-sidecar/piphi-app.json), [apps/services/piphi-modbus-rtu-sidecar/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-modbus-rtu-sidecar/pyproject.toml)
- **piphi.service.mqtt-broker**: [apps/services/piphi-mqtt-broker/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/6ae12b4585ab391ab918240a0aea0db55602d979/apps/services/piphi-mqtt-broker/Dockerfile), [apps/services/piphi-mqtt-broker/README.md](https://github.com/PiPhi-io/piphi-apps/blob/6ae12b4585ab391ab918240a0aea0db55602d979/apps/services/piphi-mqtt-broker/README.md), [apps/services/piphi-mqtt-broker/package.json](https://github.com/PiPhi-io/piphi-apps/blob/6ae12b4585ab391ab918240a0aea0db55602d979/apps/services/piphi-mqtt-broker/package.json), [apps/services/piphi-mqtt-broker/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/6ae12b4585ab391ab918240a0aea0db55602d979/apps/services/piphi-mqtt-broker/piphi-app.json), [apps/services/piphi-mqtt-broker/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/6ae12b4585ab391ab918240a0aea0db55602d979/apps/services/piphi-mqtt-broker/src/manifest.json)
- **piphi-network-433mhz**: [apps/integrations/piphi-network-433mhz/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-433mhz/Dockerfile), [apps/integrations/piphi-network-433mhz/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-433mhz/README.md), [apps/integrations/piphi-network-433mhz/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-433mhz/piphi-app.json), [apps/integrations/piphi-network-433mhz/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-433mhz/pyproject.toml), [apps/integrations/piphi-network-433mhz/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-433mhz/src/manifest.json)
- **airthings-consumer-cloud-api**: [apps/integrations/piphi-network-airthings/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-airthings/Dockerfile), [apps/integrations/piphi-network-airthings/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-airthings/README.md), [apps/integrations/piphi-network-airthings/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-airthings/piphi-app.json), [apps/integrations/piphi-network-airthings/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-airthings/pyproject.toml), [apps/integrations/piphi-network-airthings/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-airthings/src/manifest.json)
- **piphi-network-android-tv**: [apps/integrations/piphi-network-android-tv/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/Dockerfile), [apps/integrations/piphi-network-android-tv/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/README.md), [apps/integrations/piphi-network-android-tv/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/manifest.json), [apps/integrations/piphi-network-android-tv/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/piphi-app.json), [apps/integrations/piphi-network-android-tv/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/pyproject.toml), [apps/integrations/piphi-network-android-tv/src/piphi_network_android_tv/state.py](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/src/piphi_network_android_tv/state.py), [apps/integrations/piphi-network-android-tv/tests/test_install_contract.py](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-android-tv/tests/test_install_contract.py)
- **aqara-open-api**: [apps/integrations/piphi-network-aqara/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-aqara/Dockerfile), [apps/integrations/piphi-network-aqara/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-aqara/README.md), [apps/integrations/piphi-network-aqara/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-aqara/piphi-app.json), [apps/integrations/piphi-network-aqara/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-aqara/pyproject.toml), [apps/integrations/piphi-network-aqara/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-aqara/src/manifest.json)
- **atmotube-pro-ble**: [apps/integrations/piphi-network-atmotube/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-atmotube/Dockerfile), [apps/integrations/piphi-network-atmotube/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-atmotube/README.md), [apps/integrations/piphi-network-atmotube/go.mod](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-atmotube/go.mod), [apps/integrations/piphi-network-atmotube/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-atmotube/piphi-app.json), [apps/integrations/piphi-network-atmotube/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-atmotube/src/manifest.json)
- **awair-element-local-api**: [apps/integrations/piphi-network-awair-element/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-awair-element/Dockerfile), [apps/integrations/piphi-network-awair-element/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-awair-element/README.md), [apps/integrations/piphi-network-awair-element/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-awair-element/piphi-app.json), [apps/integrations/piphi-network-awair-element/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-awair-element/pyproject.toml), [apps/integrations/piphi-network-awair-element/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-awair-element/src/manifest.json)
- **piphi-network-bacnet**: [apps/integrations/piphi-network-bacnet/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bacnet/Dockerfile), [apps/integrations/piphi-network-bacnet/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bacnet/README.md), [apps/integrations/piphi-network-bacnet/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bacnet/manifest.json), [apps/integrations/piphi-network-bacnet/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bacnet/piphi-app.json), [apps/integrations/piphi-network-bacnet/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bacnet/pyproject.toml)
- **piphi-network-bambu-lab**: [apps/integrations/piphi-network-bambu-lab/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bambu-lab/Dockerfile), [apps/integrations/piphi-network-bambu-lab/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bambu-lab/README.md), [apps/integrations/piphi-network-bambu-lab/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bambu-lab/manifest.json), [apps/integrations/piphi-network-bambu-lab/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bambu-lab/piphi-app.json), [apps/integrations/piphi-network-bambu-lab/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bambu-lab/pyproject.toml)
- **piphi-network-bermuda-presence**: [apps/integrations/piphi-network-bermuda-presence/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bermuda-presence/Dockerfile), [apps/integrations/piphi-network-bermuda-presence/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bermuda-presence/README.md), [apps/integrations/piphi-network-bermuda-presence/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bermuda-presence/manifest.json), [apps/integrations/piphi-network-bermuda-presence/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bermuda-presence/piphi-app.json), [apps/integrations/piphi-network-bermuda-presence/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bermuda-presence/pyproject.toml), [apps/integrations/piphi-network-bermuda-presence/src/piphi_network_bermuda_presence/schemas.py](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-bermuda-presence/src/piphi_network_bermuda_presence/schemas.py)
- **piphi-network-daikin-onecta**: [apps/integrations/piphi-network-daikin-onecta/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-daikin-onecta/Dockerfile), [apps/integrations/piphi-network-daikin-onecta/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-daikin-onecta/README.md), [apps/integrations/piphi-network-daikin-onecta/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-daikin-onecta/manifest.json), [apps/integrations/piphi-network-daikin-onecta/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-daikin-onecta/piphi-app.json), [apps/integrations/piphi-network-daikin-onecta/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-daikin-onecta/pyproject.toml)
- **piphi-network-dyson**: [apps/integrations/piphi-network-dyson/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-dyson/Dockerfile), [apps/integrations/piphi-network-dyson/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-dyson/README.md), [apps/integrations/piphi-network-dyson/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-dyson/manifest.json), [apps/integrations/piphi-network-dyson/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-dyson/piphi-app.json), [apps/integrations/piphi-network-dyson/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-dyson/pyproject.toml), [apps/integrations/piphi-network-dyson/src/piphi_network_dyson/state.py](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-dyson/src/piphi_network_dyson/state.py)
- **piphi-network-huawei-solar**: [apps/integrations/piphi-network-huawei-solar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-huawei-solar/Dockerfile), [apps/integrations/piphi-network-huawei-solar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-huawei-solar/README.md), [apps/integrations/piphi-network-huawei-solar/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-huawei-solar/manifest.json), [apps/integrations/piphi-network-huawei-solar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-huawei-solar/piphi-app.json), [apps/integrations/piphi-network-huawei-solar/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-huawei-solar/pyproject.toml)
- **piphi-network-i2c**: [apps/integrations/piphi-network-i2c/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-i2c/Dockerfile), [apps/integrations/piphi-network-i2c/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-i2c/README.md), [apps/integrations/piphi-network-i2c/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-i2c/piphi-app.json), [apps/integrations/piphi-network-i2c/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-i2c/pyproject.toml), [apps/integrations/piphi-network-i2c/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-i2c/src/manifest.json)
- **piphi-network-ipp**: [apps/integrations/piphi-network-ipp/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-ipp/Dockerfile), [apps/integrations/piphi-network-ipp/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-ipp/README.md), [apps/integrations/piphi-network-ipp/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-ipp/manifest.json), [apps/integrations/piphi-network-ipp/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-ipp/piphi-app.json), [apps/integrations/piphi-network-ipp/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-ipp/pyproject.toml)
- **piphi-network-kaiterra-api**: [apps/integrations/piphi-network-kaiterra-api/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-kaiterra-api/Dockerfile), [apps/integrations/piphi-network-kaiterra-api/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-kaiterra-api/README.md), [apps/integrations/piphi-network-kaiterra-api/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-kaiterra-api/piphi-app.json), [apps/integrations/piphi-network-kaiterra-api/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-kaiterra-api/pyproject.toml), [apps/integrations/piphi-network-kaiterra-api/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-kaiterra-api/src/manifest.json)
- **piphi-network-knx**: [apps/integrations/piphi-network-knx/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-knx/Dockerfile), [apps/integrations/piphi-network-knx/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-knx/README.md), [apps/integrations/piphi-network-knx/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-knx/manifest.json), [apps/integrations/piphi-network-knx/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-knx/piphi-app.json), [apps/integrations/piphi-network-knx/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-knx/pyproject.toml)
- **piphi-network-llm-vision**: [apps/services/piphi-network-llm-vision/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-llm-vision/Dockerfile), [apps/services/piphi-network-llm-vision/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-llm-vision/README.md), [apps/services/piphi-network-llm-vision/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-llm-vision/manifest.json), [apps/services/piphi-network-llm-vision/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-llm-vision/piphi-app.json), [apps/services/piphi-network-llm-vision/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-llm-vision/pyproject.toml)
- **piphi-network-matter-integration**: [apps/integrations/piphi-network-matter/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-matter/Dockerfile), [apps/integrations/piphi-network-matter/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-matter/README.md), [apps/integrations/piphi-network-matter/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-matter/manifest.json), [apps/integrations/piphi-network-matter/package.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-matter/package.json), [apps/integrations/piphi-network-matter/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-matter/piphi-app.json)
- **piphi-network-met-no**: [apps/integrations/piphi-network-met-no/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-met-no/Dockerfile), [apps/integrations/piphi-network-met-no/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-met-no/README.md), [apps/integrations/piphi-network-met-no/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-met-no/manifest.json), [apps/integrations/piphi-network-met-no/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-met-no/piphi-app.json), [apps/integrations/piphi-network-met-no/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-met-no/pyproject.toml)
- **piphi-network-midea-ac-lan**: [apps/integrations/piphi-network-midea-ac-lan/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-midea-ac-lan/Dockerfile), [apps/integrations/piphi-network-midea-ac-lan/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-midea-ac-lan/README.md), [apps/integrations/piphi-network-midea-ac-lan/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-midea-ac-lan/manifest.json), [apps/integrations/piphi-network-midea-ac-lan/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-midea-ac-lan/piphi-app.json), [apps/integrations/piphi-network-midea-ac-lan/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-midea-ac-lan/pyproject.toml)
- **piphi-network-mikrotik-router**: [apps/integrations/piphi-network-mikrotik-router/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-mikrotik-router/Dockerfile), [apps/integrations/piphi-network-mikrotik-router/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-mikrotik-router/README.md), [apps/integrations/piphi-network-mikrotik-router/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-mikrotik-router/manifest.json), [apps/integrations/piphi-network-mikrotik-router/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-mikrotik-router/piphi-app.json), [apps/integrations/piphi-network-mikrotik-router/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-mikrotik-router/pyproject.toml)
- **piphi-network-modbus**: [apps/integrations/piphi-network-modbus/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-modbus/Dockerfile), [apps/integrations/piphi-network-modbus/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-modbus/README.md), [apps/integrations/piphi-network-modbus/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-modbus/manifest.json), [apps/integrations/piphi-network-modbus/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-modbus/piphi-app.json), [apps/integrations/piphi-network-modbus/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-modbus/pyproject.toml), [apps/integrations/piphi-network-modbus/src/piphi_network_modbus/state.py](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-modbus/src/piphi_network_modbus/state.py)
- **piphi-network-nut**: [apps/integrations/piphi-network-nut/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-nut/Dockerfile), [apps/integrations/piphi-network-nut/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-nut/README.md), [apps/integrations/piphi-network-nut/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-nut/manifest.json), [apps/integrations/piphi-network-nut/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-nut/piphi-app.json), [apps/integrations/piphi-network-nut/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-nut/pyproject.toml)
- **piphi-network-octopus-energy**: [apps/integrations/piphi-network-octopus-energy/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-octopus-energy/Dockerfile), [apps/integrations/piphi-network-octopus-energy/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-octopus-energy/README.md), [apps/integrations/piphi-network-octopus-energy/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-octopus-energy/manifest.json), [apps/integrations/piphi-network-octopus-energy/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-octopus-energy/piphi-app.json), [apps/integrations/piphi-network-octopus-energy/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-octopus-energy/pyproject.toml)
- **piphi-network-openepaperlink**: [apps/integrations/piphi-network-openepaperlink/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-openepaperlink/Dockerfile), [apps/integrations/piphi-network-openepaperlink/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-openepaperlink/README.md), [apps/integrations/piphi-network-openepaperlink/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-openepaperlink/manifest.json), [apps/integrations/piphi-network-openepaperlink/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-openepaperlink/piphi-app.json), [apps/integrations/piphi-network-openepaperlink/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-openepaperlink/pyproject.toml)
- **piphi-network-passive-ble-monitor**: [apps/integrations/piphi-network-passive-ble-monitor/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-passive-ble-monitor/Dockerfile), [apps/integrations/piphi-network-passive-ble-monitor/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-passive-ble-monitor/README.md), [apps/integrations/piphi-network-passive-ble-monitor/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-passive-ble-monitor/manifest.json), [apps/integrations/piphi-network-passive-ble-monitor/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-passive-ble-monitor/piphi-app.json), [apps/integrations/piphi-network-passive-ble-monitor/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-passive-ble-monitor/pyproject.toml)
- **piphi-network-pfsense**: [apps/integrations/piphi-network-pfsense/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-pfsense/Dockerfile), [apps/integrations/piphi-network-pfsense/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-pfsense/README.md), [apps/integrations/piphi-network-pfsense/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-pfsense/manifest.json), [apps/integrations/piphi-network-pfsense/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-pfsense/piphi-app.json), [apps/integrations/piphi-network-pfsense/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-pfsense/pyproject.toml)
- **piphi-network-plex**: [apps/integrations/piphi-network-plex/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-plex/Dockerfile), [apps/integrations/piphi-network-plex/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-plex/README.md), [apps/integrations/piphi-network-plex/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-plex/manifest.json), [apps/integrations/piphi-network-plex/package.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-plex/package.json), [apps/integrations/piphi-network-plex/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-plex/piphi-app.json), [apps/integrations/piphi-network-plex/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-plex/pyproject.toml)
- **piphi-network-reolink**: [apps/integrations/piphi-network-reolink/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-reolink/Dockerfile), [apps/integrations/piphi-network-reolink/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-reolink/README.md), [apps/integrations/piphi-network-reolink/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-reolink/manifest.json), [apps/integrations/piphi-network-reolink/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-reolink/piphi-app.json), [apps/integrations/piphi-network-reolink/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-reolink/pyproject.toml)
- **piphi-network-sense**: [apps/integrations/piphi-network-sense/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sense/Dockerfile), [apps/integrations/piphi-network-sense/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sense/README.md), [apps/integrations/piphi-network-sense/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sense/manifest.json), [apps/integrations/piphi-network-sense/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sense/piphi-app.json), [apps/integrations/piphi-network-sense/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sense/pyproject.toml)
- **piphi-network-shelly**: [apps/integrations/piphi-network-shelly/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-shelly/Dockerfile), [apps/integrations/piphi-network-shelly/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-shelly/README.md), [apps/integrations/piphi-network-shelly/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-shelly/manifest.json), [apps/integrations/piphi-network-shelly/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-shelly/piphi-app.json), [apps/integrations/piphi-network-shelly/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-shelly/pyproject.toml)
- **piphi-network-solaredge**: [apps/integrations/piphi-network-solaredge/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-solaredge/Dockerfile), [apps/integrations/piphi-network-solaredge/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-solaredge/README.md), [apps/integrations/piphi-network-solaredge/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-solaredge/manifest.json), [apps/integrations/piphi-network-solaredge/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-solaredge/piphi-app.json), [apps/integrations/piphi-network-solaredge/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-solaredge/pyproject.toml)
- **piphi-network-sonoff-lan**: [apps/integrations/piphi-network-sonoff-lan/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sonoff-lan/Dockerfile), [apps/integrations/piphi-network-sonoff-lan/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sonoff-lan/README.md), [apps/integrations/piphi-network-sonoff-lan/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sonoff-lan/manifest.json), [apps/integrations/piphi-network-sonoff-lan/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sonoff-lan/piphi-app.json), [apps/integrations/piphi-network-sonoff-lan/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-sonoff-lan/pyproject.toml)
- **piphi-network-spi**: [apps/integrations/piphi-network-spi/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-spi/Dockerfile), [apps/integrations/piphi-network-spi/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-spi/README.md), [apps/integrations/piphi-network-spi/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-spi/piphi-app.json), [apps/integrations/piphi-network-spi/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-spi/pyproject.toml), [apps/integrations/piphi-network-spi/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-spi/src/manifest.json)
- **piphi-network-steam**: [apps/integrations/piphi-network-steam/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-steam/Dockerfile), [apps/integrations/piphi-network-steam/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-steam/README.md), [apps/integrations/piphi-network-steam/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-steam/piphi-app.json), [apps/integrations/piphi-network-steam/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-steam/pyproject.toml), [apps/integrations/piphi-network-steam/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-steam/src/manifest.json)
- **piphi-network-tapo-cameras**: [apps/integrations/piphi-network-tapo-cameras/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tapo-cameras/Dockerfile), [apps/integrations/piphi-network-tapo-cameras/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tapo-cameras/README.md), [apps/integrations/piphi-network-tapo-cameras/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tapo-cameras/manifest.json), [apps/integrations/piphi-network-tapo-cameras/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tapo-cameras/piphi-app.json), [apps/integrations/piphi-network-tapo-cameras/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tapo-cameras/pyproject.toml)
- **piphi-network-tesla-ev**: [apps/integrations/piphi-network-tesla-ev/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tesla-ev/Dockerfile), [apps/integrations/piphi-network-tesla-ev/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tesla-ev/README.md), [apps/integrations/piphi-network-tesla-ev/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tesla-ev/piphi-app.json), [apps/integrations/piphi-network-tesla-ev/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tesla-ev/pyproject.toml), [apps/integrations/piphi-network-tesla-ev/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tesla-ev/src/manifest.json)
- **lg-thinq-connect-api**: [apps/integrations/piphi-network-thinqconnect/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-thinqconnect/Dockerfile), [apps/integrations/piphi-network-thinqconnect/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-thinqconnect/README.md), [apps/integrations/piphi-network-thinqconnect/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-thinqconnect/piphi-app.json), [apps/integrations/piphi-network-thinqconnect/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-thinqconnect/pyproject.toml), [apps/integrations/piphi-network-thinqconnect/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-thinqconnect/src/manifest.json)
- **tp-link-kasa-local-api**: [apps/integrations/piphi-network-tp-link/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tp-link/Dockerfile), [apps/integrations/piphi-network-tp-link/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tp-link/README.md), [apps/integrations/piphi-network-tp-link/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tp-link/piphi-app.json), [apps/integrations/piphi-network-tp-link/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tp-link/pyproject.toml), [apps/integrations/piphi-network-tp-link/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tp-link/src/manifest.json)
- **piphi-network-tuya**: [apps/integrations/piphi-network-tuya/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tuya/Dockerfile), [apps/integrations/piphi-network-tuya/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tuya/README.md), [apps/integrations/piphi-network-tuya/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tuya/piphi-app.json), [apps/integrations/piphi-network-tuya/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tuya/pyproject.toml), [apps/integrations/piphi-network-tuya/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-tuya/src/manifest.json)
- **piphi-network-washdata**: [apps/integrations/piphi-network-washdata/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-washdata/Dockerfile), [apps/integrations/piphi-network-washdata/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-washdata/README.md), [apps/integrations/piphi-network-washdata/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-washdata/manifest.json), [apps/integrations/piphi-network-washdata/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-washdata/piphi-app.json), [apps/integrations/piphi-network-washdata/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-washdata/pyproject.toml)
- **piphi-network-waste-collection**: [apps/integrations/piphi-network-waste-collection/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-waste-collection/Dockerfile), [apps/integrations/piphi-network-waste-collection/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-waste-collection/README.md), [apps/integrations/piphi-network-waste-collection/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-waste-collection/manifest.json), [apps/integrations/piphi-network-waste-collection/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-waste-collection/piphi-app.json), [apps/integrations/piphi-network-waste-collection/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-waste-collection/pyproject.toml)
- **piphi-network-weatherxm**: [apps/integrations/piphi-network-weatherxm/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-weatherxm/Dockerfile), [apps/integrations/piphi-network-weatherxm/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-weatherxm/README.md), [apps/integrations/piphi-network-weatherxm/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-weatherxm/piphi-app.json), [apps/integrations/piphi-network-weatherxm/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-weatherxm/pyproject.toml), [apps/integrations/piphi-network-weatherxm/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-weatherxm/src/manifest.json)
- **piphi-network-wled**: [apps/integrations/piphi-network-wled/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-wled/Dockerfile), [apps/integrations/piphi-network-wled/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-wled/README.md), [apps/integrations/piphi-network-wled/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-wled/manifest.json), [apps/integrations/piphi-network-wled/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-wled/piphi-app.json), [apps/integrations/piphi-network-wled/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-wled/pyproject.toml)
- **piphi-network-zigbee**: [apps/integrations/piphi-network-zigbee/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zigbee/Dockerfile), [apps/integrations/piphi-network-zigbee/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zigbee/README.md), [apps/integrations/piphi-network-zigbee/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zigbee/piphi-app.json), [apps/integrations/piphi-network-zigbee/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zigbee/pyproject.toml), [apps/integrations/piphi-network-zigbee/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zigbee/src/manifest.json)
- **piphi.service.zigbee2mqtt-sidecar**: [apps/services/piphi-network-zigbee2mqtt/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-zigbee2mqtt/Dockerfile), [apps/services/piphi-network-zigbee2mqtt/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-zigbee2mqtt/README.md), [apps/services/piphi-network-zigbee2mqtt/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-zigbee2mqtt/piphi-app.json), [apps/services/piphi-network-zigbee2mqtt/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-zigbee2mqtt/pyproject.toml), [apps/services/piphi-network-zigbee2mqtt/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-network-zigbee2mqtt/src/manifest.json)
- **piphi-network-zwave**: [apps/integrations/piphi-network-zwave/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zwave/Dockerfile), [apps/integrations/piphi-network-zwave/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zwave/README.md), [apps/integrations/piphi-network-zwave/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zwave/manifest.json), [apps/integrations/piphi-network-zwave/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zwave/piphi-app.json), [apps/integrations/piphi-network-zwave/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/integrations/piphi-network-zwave/pyproject.toml)
- **piphi.service.rtl433-bridge**: [apps/services/piphi-rtl433-bridge/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-rtl433-bridge/Dockerfile), [apps/services/piphi-rtl433-bridge/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-rtl433-bridge/README.md), [apps/services/piphi-rtl433-bridge/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-rtl433-bridge/piphi-app.json), [apps/services/piphi-rtl433-bridge/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-rtl433-bridge/pyproject.toml), [apps/services/piphi-rtl433-bridge/src/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-rtl433-bridge/src/manifest.json)
- **piphi.service.webrtc-sidecar**: [apps/services/piphi-webrtc-sidecar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-webrtc-sidecar/Dockerfile), [apps/services/piphi-webrtc-sidecar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-webrtc-sidecar/README.md), [apps/services/piphi-webrtc-sidecar/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-webrtc-sidecar/manifest.json), [apps/services/piphi-webrtc-sidecar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-webrtc-sidecar/piphi-app.json), [apps/services/piphi-webrtc-sidecar/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-webrtc-sidecar/pyproject.toml)
- **piphi.service.wyze-camera-bridge**: [apps/services/piphi-wyze-camera-service/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-wyze-camera-service/Dockerfile), [apps/services/piphi-wyze-camera-service/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-wyze-camera-service/README.md), [apps/services/piphi-wyze-camera-service/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-wyze-camera-service/manifest.json), [apps/services/piphi-wyze-camera-service/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-wyze-camera-service/piphi-app.json), [apps/services/piphi-wyze-camera-service/pyproject.toml](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-wyze-camera-service/pyproject.toml)
- **piphi-zwave-js-sidecar**: [apps/services/piphi-zwave-js-sidecar/Dockerfile](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-zwave-js-sidecar/Dockerfile), [apps/services/piphi-zwave-js-sidecar/README.md](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-zwave-js-sidecar/README.md), [apps/services/piphi-zwave-js-sidecar/manifest.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-zwave-js-sidecar/manifest.json), [apps/services/piphi-zwave-js-sidecar/package.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-zwave-js-sidecar/package.json), [apps/services/piphi-zwave-js-sidecar/piphi-app.json](https://github.com/PiPhi-io/piphi-apps/blob/403ae0011f7f31be72e869d70bab90c698b2cb3e/apps/services/piphi-zwave-js-sidecar/piphi-app.json)
