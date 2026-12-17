// mirchi-bar.swift — Native macOS Menu-Bar App for Mirchi 🌶️ + Smriti ☀
//
// Mirchi — Scoville-graded Slack & email, because "quick question" rarely is.
//
// Features:
//   - Custom CoreGraphics Thermal Red Chili (`🌶️`) vector icon + Scoville heat color/pulse scaling
//   - Three seamless operating modes:
//       1) `mirchi_only`   ("🌶️ Mirchi"): Compact Slack & Email Council Radar
//       2) `mirchi_smriti` ("🌶️ + Smriti"): Side-by-side Radar + single-list Smriti Action Scratchpad
//       3) `smriti_only`   ("☀ Smriti"): Calm Focus Scratchpad mode (hides radar & urgent menu-bar count)
//   - Native Detachable Floating Smriti Sticky NSPanel (`NSWindowLevel.floating` across all Spaces)
//   - Global outside-click & app-resign dismissal so clicking Chrome/Desktop always closes the popover cleanly
//   - Reboot-proof notch-safe `Preferred Position = 120.0`, lid-wake recovery, and WebKit OOM/Jetsam auto-healing

import Cocoa
import CoreAudio
import CoreGraphics
import WebKit

final class MirchiWebUIDelegate: NSObject, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    var onWebContentTerminated: (() -> Void)?
    var onToggleFloatingSmriti: (() -> Void)?
    var onToggleResizableWindow: (() -> Void)?
    var onSetPopoverSize: ((CGFloat, CGFloat, Bool) -> Void)?

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "mirchiNative",
              let dict = message.body as? [String: Any],
              let act = dict["action"] as? String else { return }
        if act == "toggleFloatingSmriti" {
            DispatchQueue.main.async { [weak self] in
                self?.onToggleFloatingSmriti?()
            }
        } else if act == "toggleResizableWindow" {
            DispatchQueue.main.async { [weak self] in
                self?.onToggleResizableWindow?()
            }
        } else if act == "setPopoverSize" {
            let w = (dict["width"] as? Double) ?? 680.0
            let h = (dict["height"] as? Double) ?? 570.0
            let maxScreen = (dict["maxScreen"] as? Bool) ?? false
            DispatchQueue.main.async { [weak self] in
                self?.onSetPopoverSize?(CGFloat(w), CGFloat(h), maxScreen)
            }
        }
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if let url = navigationAction.request.url,
           let host = url.host?.lowercased(),
           host != "127.0.0.1" && host != "localhost" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            if url.host == "127.0.0.1" && url.path.hasPrefix("/smriti") {
                onToggleFloatingSmriti?()
                return nil
            }
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    @available(macOS 12.0, *)
    func webView(
        _ webView: WKWebView,
        requestMediaCapturePermissionFor origin: WKSecurityOrigin,
        initiatedByFrame frame: WKFrameInfo,
        type: WKMediaCaptureType,
        decisionHandler: @escaping (WKPermissionDecision) -> Void
    ) {
        decisionHandler(.deny)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        fputs("[mirchi-bar] WKWebView WebContent process terminated (OOM/Jetsam) — auto-recovering!\n", stderr)
        onWebContentTerminated?()
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var statusItem: NSStatusItem?
    private let popover = NSPopover()
    private var webView: WKWebView!
    private var stickyPanel: NSPanel?
    private var stickyWebView: WKWebView?
    private var fullWindow: NSWindow?
    private var fullWebView: WKWebView?
    private let webDelegate = MirchiWebUIDelegate()
    private let stickyDelegate = MirchiWebUIDelegate()
    private let fullDelegate = MirchiWebUIDelegate()
    private var globalClickMonitor: Any?
    private var badgeTimer: Timer?
    private var pulseTimer: Timer?
    private var autoClosePeekWork: DispatchWorkItem?
    private var postCallPeekWork: DispatchWorkItem?
    private var redCount: Int = 0
    private var leadRedCount: Int = 0
    private var oldestRedHours: Double = 0.0
    private var ackCount: Int = 0
    private var smritiOpenCount: Int = 0
    private var updateAvailable: Bool = false
    private var updateBehindCount: Int = 0
    private var appMode: String = "mirchi_only"
    private var autoPopupEnabled: Bool = true
    private var autoPopupIntervalMinutes: Int = 60
    private var activeWindowsSpec: String = "10:00-16:00,19:00-22:00"
    private var weekdaysOnly: Bool = true
    private var deferOnZoomOrMic: Bool = true
    private var wasInCall: Bool = false
    private var lastAutoPeekEpoch: TimeInterval = Date().timeIntervalSince1970
    private var lastUserClickEpoch: TimeInterval = 0
    private var isPassivePeekOpen: Bool = false
    private var pulsePhase: Double = 0.0
    private var menuBarSlotCursor: Int = 0
    private var lastHealthyStatusFrameEpoch: TimeInterval = Date().timeIntervalSince1970
    private let candidateRightMenuBarSlots: [Double] = [156.0, 118.0, 204.0, 248.0, 312.0, 356.0, 412.0]
    private let barBuildStamp: String = {
        let exe = Bundle.main.executablePath ?? CommandLine.arguments.first ?? ""
        if let attrs = try? FileManager.default.attributesOfItem(atPath: exe),
           let dt = attrs[.modificationDate] as? Date {
            return String(Int(dt.timeIntervalSince1970))
        }
        return "0"
    }()
    private var statusHeartbeatPath: String {
        let home = ProcessInfo.processInfo.environment["MIRCHI_HOME"]
            ?? ((ProcessInfo.processInfo.environment["HOME"] ?? NSHomeDirectory()) + "/.mirchi")
        return home + "/bar-status.json"
    }
    private let serverPort: Int = {
        if let raw = ProcessInfo.processInfo.environment["MIRCHI_PORT"], let p = Int(raw) {
            return p
        }
        return 19477
    }()

    private var serverURL: URL {
        return URL(string: "http://127.0.0.1:\(serverPort)/")!
    }

    private var smritiURL: URL {
        return URL(string: "http://127.0.0.1:\(serverPort)/?mode=smriti_only&sticky=1")!
    }

    private var fullWindowURL: URL {
        return URL(string: "http://127.0.0.1:\(serverPort)/?window=1")!
    }

    private var deckURL: URL {
        return URL(string: "http://127.0.0.1:\(serverPort)/deck")!
    }

    private var guideURL: URL {
        return URL(string: "http://127.0.0.1:\(serverPort)/guide")!
    }

    private var guidePDFURL: URL {
        return URL(string: "http://127.0.0.1:\(serverPort)/guide.pdf")!
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        installStandardEditMenu()

        // Compact default menu-bar popover (660x560) — expands smoothly ("flaps open") ONLY when user requests Details or Split view!
        let defaultW: CGFloat = 660
        let defaultH: CGFloat = 560

        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.userContentController.add(webDelegate, name: "mirchiNative")

        webView = WKWebView(frame: NSRect(x: 0, y: 0, width: defaultW, height: defaultH), configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.uiDelegate = webDelegate
        webView.navigationDelegate = webDelegate
        webDelegate.onWebContentTerminated = { [weak self] in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                guard let self = self else { return }
                self.webView.load(URLRequest(url: self.serverURL))
            }
        }
        webDelegate.onToggleFloatingSmriti = { [weak self] in
            self?.toggleFloatingSmritiAction()
        }
        webDelegate.onToggleResizableWindow = { [weak self] in
            self?.toggleResizableWindowAction()
        }
        webDelegate.onSetPopoverSize = { [weak self] reqW, reqH, isMax in
            guard let self = self else { return }
            let vf = (self.statusItem?.button?.window?.screen ?? NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
                ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
            let targetW = isMax ? floor(vf.width * 0.94) : min(max(reqW, 560), floor(vf.width * 0.96))
            let targetH = isMax ? floor(vf.height * 0.90) : min(max(reqH, 480), floor(vf.height * 0.92))
            let newSize = NSSize(width: targetW, height: targetH)
            if abs(self.popover.contentSize.width - newSize.width) > 2 || abs(self.popover.contentSize.height - newSize.height) > 2 {
                self.popover.contentSize = newSize
            }
        }

        let vc = NSViewController()
        vc.view = webView
        popover.contentSize = NSSize(width: defaultW, height: defaultH)
        popover.behavior = .transient
        popover.animates = true
        popover.contentViewController = vc

        // Seed a notch-safe rightmost menu-bar slot (`156.0` from right edge, right between Clock/BentoBox and WiFi)
        pinStatusItemToRightSafeZone(forceOverwrite: false)

        rebuildStatusItem()
        waitForServerThenLoad(attempt: 0)
        for bootDelay in [1.0, 2.5, 5.0, 9.0, 15.0, 25.0, 45.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + bootDelay) { [weak self] in
                self?.verifyStatusItemVisibleOnScreen()
                self?.pollHealthBadge()
            }
        }

        pollHealthBadge()
        badgeTimer = Timer.scheduledTimer(withTimeInterval: 20.0, repeats: true) { [weak self] _ in
            self?.pollHealthBadge()
            self?.verifyStatusItemVisibleOnScreen()
            self?.evaluateScheduleAndCallState()
        }
        if let bt = badgeTimer {
            RunLoop.main.add(bt, forMode: .common)
        }
        pulseTimer = Timer(timeInterval: 0.055, repeats: true) { [weak self] _ in
            self?.tickThermalPulse()
        }
        if let pt = pulseTimer {
            RunLoop.main.add(pt, forMode: .common)
        }

        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleSystemWake(_:)),
            name: NSWorkspace.didWakeNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleScreenChange(_:)),
            name: NSApplication.didChangeScreenParametersNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleAppResignActive(_:)),
            name: NSApplication.didResignActiveNotification,
            object: nil
        )
        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleActiveSpaceChange(_:)),
            name: NSWorkspace.activeSpaceDidChangeNotification,
            object: nil
        )
    }

    private func installStandardEditMenu() {
        // Without a standard Edit NSMenu on NSApp.mainMenu, accessory LSUIElement apps swallow
        // Cmd+C / Cmd+V / Cmd+X / Cmd+A / Cmd+Z inside WKWebView <input> and <textarea> fields!
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Quit Mirchi", action: #selector(quitAction), keyEquivalent: "q")
        appMenuItem.submenu = appMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func handleAppResignActive(_ note: Notification) {
        if popover.isShown {
            closePopoverCleanly()
        }
    }

    private func installOutsideClickMonitor() {
        removeOutsideClickMonitor()
        globalClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self = self, self.popover.isShown else { return }
                let mouseLoc = NSEvent.mouseLocation
                if let btnWin = self.statusItem?.button?.window, btnWin.frame.contains(mouseLoc) {
                    return
                }
                if let popWin = self.popover.contentViewController?.view.window, popWin.frame.contains(mouseLoc) {
                    return
                }
                self.closePopoverCleanly()
            }
        }
    }

    private func removeOutsideClickMonitor() {
        if let mon = globalClickMonitor {
            NSEvent.removeMonitor(mon)
            globalClickMonitor = nil
        }
    }

    private func closePopoverCleanly() {
        autoClosePeekWork?.cancel()
        isPassivePeekOpen = false
        removeOutsideClickMonitor()
        if popover.isShown {
            popover.performClose(nil)
        }
    }

    @objc private func handleSystemWake(_ note: Notification) {
        for delay in [1.5, 4.5, 9.0, 16.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                guard let self = self else { return }
                self.verifyStatusItemVisibleOnScreen()
                self.pollHealthBadge()
            }
        }
    }

    @objc private func handleScreenChange(_ note: Notification) {
        for delay in [1.0, 3.5] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                self?.verifyStatusItemVisibleOnScreen()
            }
        }
    }

    @objc private func handleActiveSpaceChange(_ note: Notification) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            self?.verifyStatusItemVisibleOnScreen()
        }
    }

    private func waitForServerThenLoad(attempt: Int) {
        guard let healthURL = URL(string: "http://127.0.0.1:\(serverPort)/api/health") else {
            webView.load(URLRequest(url: serverURL))
            return
        }
        var req = URLRequest(url: healthURL)
        req.timeoutInterval = 1.5
        URLSession.shared.dataTask(with: req) { [weak self] data, resp, err in
            DispatchQueue.main.async {
                guard let self = self else { return }
                let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
                if err == nil && status == 200 && data != nil {
                    self.webView.load(URLRequest(url: self.serverURL))
                    self.pollHealthBadge()
                } else if attempt < 25 {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
                        self?.waitForServerThenLoad(attempt: attempt + 1)
                    }
                } else {
                    self.webView.load(URLRequest(url: self.serverURL))
                }
            }
        }.resume()
    }

    private var currentPreferredMenuBarSlot: Double {
        let idx = max(0, min(menuBarSlotCursor, candidateRightMenuBarSlots.count - 1))
        return candidateRightMenuBarSlots[idx]
    }

    private func pinStatusItemToRightSafeZone(forceOverwrite: Bool, advanceSlot: Bool = false) {
        if advanceSlot {
            menuBarSlotCursor = (menuBarSlotCursor + 1) % candidateRightMenuBarSlots.count
        }
        let targetSlot = currentPreferredMenuBarSlot
        let posKey = "NSStatusItem Preferred Position app.mirchi.menubar.item"
        let visKey = "NSStatusItem Visible app.mirchi.menubar.item"
        if forceOverwrite || UserDefaults.standard.object(forKey: posKey) == nil {
            UserDefaults.standard.set(targetSlot, forKey: posKey)
        }
        UserDefaults.standard.set(true, forKey: visKey)
        CFPreferencesAppSynchronize(kCFPreferencesCurrentApplication)
    }

    private func writeStatusHeartbeat(frame: NSRect?, healthy: Bool, reason: String) {
        let now = Date().timeIntervalSince1970
        let home = ProcessInfo.processInfo.environment["MIRCHI_HOME"]
            ?? ((ProcessInfo.processInfo.environment["HOME"] ?? NSHomeDirectory()) + "/.mirchi")
        let exePath = Bundle.main.executablePath ?? CommandLine.arguments.first ?? ""
        if !exePath.isEmpty,
           let attrs = try? FileManager.default.attributesOfItem(atPath: exePath),
           let dt = attrs[.modificationDate] as? Date {
            let curStamp = String(Int(dt.timeIntervalSince1970))
            if barBuildStamp != "0" && curStamp != barBuildStamp {
                fputs("[mirchi-bar] binary mtime changed (\(curStamp) != \(barBuildStamp)) — exiting cleanly for LaunchAgent reload\n", stderr)
                exit(0)
            }
        }
        let relaunchSentinel = home + "/relaunch-bar.stamp"
        if let rawReq = try? String(contentsOfFile: relaunchSentinel, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           !rawReq.isEmpty,
           rawReq != barBuildStamp {
            try? FileManager.default.removeItem(atPath: relaunchSentinel)
            fputs("[mirchi-bar] relaunch-bar.stamp detected (\(rawReq) != \(barBuildStamp)) — exiting cleanly for LaunchAgent reload\n", stderr)
            exit(0)
        }
        let f = frame ?? .zero
        let payload: [String: Any] = [
            "updated_epoch": now,
            "pid": ProcessInfo.processInfo.processIdentifier,
            "build_stamp": barBuildStamp,
            "healthy": healthy,
            "reason": reason,
            "app_mode": appMode,
            "red_count": redCount,
            "ack_count": ackCount,
            "preferred_slot": currentPreferredMenuBarSlot,
            "window": [
                "x": Double(f.origin.x),
                "y": Double(f.origin.y),
                "width": Double(f.size.width),
                "height": Double(f.size.height),
            ],
        ]
        if let raw = try? JSONSerialization.data(withJSONObject: payload, options: []) {
            let tmpPath = statusHeartbeatPath + ".tmp"
            try? raw.write(to: URL(fileURLWithPath: tmpPath), options: .atomic)
            _ = try? FileManager.default.replaceItemAt(URL(fileURLWithPath: statusHeartbeatPath), withItemAt: URL(fileURLWithPath: tmpPath))
        }
    }

    private func escalateIfUnhealthyTooLong(frame: NSRect?, reason: String) {
        let unhealthyDuration = Date().timeIntervalSince1970 - lastHealthyStatusFrameEpoch
        if unhealthyDuration >= 75.0 {
            fputs("[mirchi-bar] guardrail: statusItem unhealthy for \(Int(unhealthyDuration))s (\(reason), frame=\(String(describing: frame))) — exiting for clean LaunchAgent relaunch\n", stderr)
            writeStatusHeartbeat(frame: frame, healthy: false, reason: "relaunch_\(reason)")
            exit(0)
        }
    }

    private func verifyStatusItemVisibleOnScreen() {
        // Early post-reboot / pre-Aqua guard: wait for WindowServer & NSScreen geometry to initialize
        let screens = NSScreen.screens
        if screens.isEmpty {
            writeStatusHeartbeat(frame: nil, healthy: false, reason: "awaiting_windowserver")
            return
        }
        guard let item = statusItem else {
            pinStatusItemToRightSafeZone(forceOverwrite: true, advanceSlot: false)
            rebuildStatusItem()
            return
        }
        item.isVisible = true
        guard let btn = item.button, let win = btn.window else {
            writeStatusHeartbeat(frame: nil, healthy: false, reason: "missing_button_window")
            pinStatusItemToRightSafeZone(forceOverwrite: true, advanceSlot: true)
            rebuildStatusItem()
            escalateIfUnhealthyTooLong(frame: nil, reason: "missing_button_window")
            return
        }
        let f = win.frame
        // Catch macOS menu-bar overflow eviction (`height == 0` or `origin.y < 0` off-screen parking)
        if f.minX <= 0 || f.minY < 0 || f.width <= 0 || f.height < 18 {
            writeStatusHeartbeat(frame: f, healthy: false, reason: "evicted_zero_or_offscreen")
            pinStatusItemToRightSafeZone(forceOverwrite: true, advanceSlot: true)
            fputs("[mirchi-bar] guardrail: statusItem evicted off-screen \(f) — rotating to right safe slot \(currentPreferredMenuBarSlot)\n", stderr)
            rebuildStatusItem()
            escalateIfUnhealthyTooLong(frame: f, reason: "evicted_zero_or_offscreen")
            return
        }
        // Catch MacBook camera notch collision: on notched displays (`safeAreaInsets.top > 0`),
        // any status item between `auxLeft.maxX` and `auxRight.minX` is hidden under the hardware notch!
        if #available(macOS 12.0, *), let screen = win.screen ?? NSScreen.main ?? screens.first {
            let auxRight = screen.auxiliaryTopRightArea ?? .zero
            let auxLeft = screen.auxiliaryTopLeftArea ?? .zero
            let hasNotch = screen.safeAreaInsets.top > 0 || (auxRight.width > 0 && auxLeft.width > 0)
            if hasNotch && auxRight.width > 0 {
                let safelyInRight = (f.minX >= auxRight.minX - 2) && (f.maxX <= screen.frame.maxX + 2)
                let safelyInLeft = auxLeft.width > 0 && (f.minX >= auxLeft.minX - 2) && (f.maxX <= auxLeft.maxX - 4)
                if !safelyInRight && !safelyInLeft {
                    writeStatusHeartbeat(frame: f, healthy: false, reason: "occluded_by_notch")
                    pinStatusItemToRightSafeZone(forceOverwrite: true, advanceSlot: true)
                    fputs("[mirchi-bar] guardrail: statusItem occluded by notch \(f) (auxLeft=\(auxLeft), auxRight=\(auxRight)) — rotating to \(currentPreferredMenuBarSlot)\n", stderr)
                    rebuildStatusItem()
                    escalateIfUnhealthyTooLong(frame: f, reason: "occluded_by_notch")
                    return
                }
            }
        }
        // Frame is confirmed visible & notch-safe!
        menuBarSlotCursor = 0
        lastHealthyStatusFrameEpoch = Date().timeIntervalSince1970
        writeStatusHeartbeat(frame: f, healthy: true, reason: "ok")
    }

    // ── Schedule Windows, Zero-Permission Mic/Zoom Call Guard & Thermal Ball Physics ──

    private func isCurrentlyInActiveWindow(now: Date = Date()) -> Bool {
        let cal = Calendar.current
        if weekdaysOnly {
            let wd = cal.component(.weekday, from: now) // 1 = Sun, 2 = Mon ... 7 = Sat
            if wd == 1 || wd == 7 {
                return false
            }
        }
        let minsNow = cal.component(.hour, from: now) * 60 + cal.component(.minute, from: now)
        let chunks = activeWindowsSpec.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        if chunks.isEmpty {
            return true
        }
        for chunk in chunks {
            let parts = chunk.split(separator: "-").map { $0.trimmingCharacters(in: .whitespaces) }
            guard parts.count == 2,
                  let startM = parseHHMM(parts[0]),
                  let endM = parseHHMM(parts[1]) else { continue }
            if startM <= endM {
                if minsNow >= startM && minsNow < endM { return true }
            } else {
                // Overnight window (e.g. 22:00-02:00)
                if minsNow >= startM || minsNow < endM { return true }
            }
        }
        return false
    }

    private func parseHHMM(_ raw: String) -> Int? {
        let p = raw.split(separator: ":")
        guard p.count == 2, let h = Int(p[0]), let m = Int(p[1]), h >= 0, h <= 24, m >= 0, m < 60 else {
            return nil
        }
        return h * 60 + m
    }

    private func isDefaultMicActive() -> Bool {
        var devAddr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultInputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var deviceID = AudioDeviceID(0)
        var propSize = UInt32(MemoryLayout<AudioDeviceID>.size)
        let status = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &devAddr, 0, nil, &propSize, &deviceID)
        guard status == noErr && deviceID != kAudioObjectUnknown else { return false }

        var runAddr = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyDeviceIsRunningSomewhere,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var isRunning: UInt32 = 0
        var runSize = UInt32(MemoryLayout<UInt32>.size)
        let rStatus = AudioObjectGetPropertyData(deviceID, &runAddr, 0, nil, &runSize, &isRunning)
        return rStatus == noErr && isRunning != 0
    }

    private func isZoomMeetingRunning() -> Bool {
        for app in NSWorkspace.shared.runningApplications {
            let bid = (app.bundleIdentifier ?? "").lowercased()
            let name = (app.localizedName ?? "").lowercased()
            if bid.contains("zoom.us.cpthost") || name == "cpthost" {
                return true
            }
        }
        // Also check onscreen window owner names (owner name requires zero Screen Recording TCC permission)
        if let winList = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] {
            var zoomWindows = 0
            for w in winList {
                let owner = ((w[kCGWindowOwnerName as String] as? String) ?? "").lowercased()
                let layer = (w[kCGWindowLayer as String] as? Int) ?? 0
                if owner.contains("zoom.us") && layer == 0 {
                    if let b = w[kCGWindowBounds as String] as? [String: Any],
                       let ww = b["Width"] as? Double,
                       let hh = b["Height"] as? Double,
                       ww >= 320 && hh >= 220 {
                        zoomWindows += 1
                    }
                }
            }
            if zoomWindows >= 2 {
                return true
            }
        }
        return false
    }

    private func isInCallOrMicActive() -> Bool {
        guard deferOnZoomOrMic else { return false }
        return isDefaultMicActive() || isZoomMeetingRunning()
    }

    private func currentHeatTier() -> Int {
        if appMode == "smriti_only" { return 0 }
        // Whenever RED > 0, keep the chili bright & pulsating so urgent items are unmistakable at any hour!
        if redCount >= 6 || oldestRedHours >= 12.0 || leadRedCount >= 3 { return 3 }
        if redCount >= 3 || oldestRedHours >= 4.0 || leadRedCount >= 1 { return 2 }
        if redCount >= 1 { return 1 }
        if !isCurrentlyInActiveWindow() { return -1 } // Off-hours calm ember only when 0 REDs
        return 0
    }

    private func pulseFrequencyHz(tier: Int) -> Double {
        let offHoursScale = isCurrentlyInActiveWindow() ? 1.0 : 0.65
        switch tier {
        case 1: return 0.55 * offHoursScale
        case 2: return 0.85 * offHoursScale
        case 3: return 1.25 * offHoursScale
        default: return 0.0
        }
    }

    private func effectiveAutoPeekIntervalSeconds() -> TimeInterval {
        let baseMins = Double(max(10, autoPopupIntervalMinutes))
        let scale: Double
        if redCount >= 6 || oldestRedHours >= 12.0 {
            scale = 0.25
        } else if redCount >= 3 || oldestRedHours >= 4.0 {
            scale = 0.50
        } else if redCount >= 1 {
            scale = 0.75
        } else {
            scale = 1.00
        }
        let mins = max(15.0, baseMins * scale)
        return mins * 60.0
    }

    private func tickThermalPulse() {
        let tier = currentHeatTier()
        let inCall = isInCallOrMicActive()
        if tier <= 0 || inCall {
            if pulsePhase != 0.0 {
                pulsePhase = 0.0
                statusItem?.button?.image = makeChiliIcon(heatTier: tier, pulseLevel: 0.0)
                updateStatusLabel(inCall: inCall, pulseLevel: 0.0)
            } else if statusItem?.button?.image == nil {
                statusItem?.button?.image = makeChiliIcon(heatTier: tier, pulseLevel: 0.0)
            }
            return
        }
        let freq = pulseFrequencyHz(tier: tier)
        let now = Date().timeIntervalSince1970
        let wave = 0.5 * (1.0 + sin(now * freq * 2.0 * Double.pi))
        pulsePhase = wave
        statusItem?.button?.image = makeChiliIcon(heatTier: tier, pulseLevel: CGFloat(wave))
        updateStatusLabel(inCall: inCall, pulseLevel: CGFloat(wave))
    }

    private func triggerPassiveAutoPeek(reason: String) {
        guard appMode != "smriti_only",
              autoPopupEnabled,
              isCurrentlyInActiveWindow(),
              !isInCallOrMicActive(),
              !popover.isShown,
              let btn = statusItem?.button else { return }

        lastAutoPeekEpoch = Date().timeIntervalSince1970
        isPassivePeekOpen = true
        ensureWebViewLoaded()
        // Passive peek: NEVER call NSApp.activate so we never steal keyboard focus from iTerm2 / Sublime!
        popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
        installOutsideClickMonitor()
        fputs("[mirchi-bar] passive auto-peek (\(reason)) red=\(redCount) oldest=\(oldestRedHours)h\n", stderr)

        autoClosePeekWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self = self else { return }
            if self.popover.isShown && self.isPassivePeekOpen {
                self.closePopoverCleanly()
            }
        }
        autoClosePeekWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 22.0, execute: work)
    }

    private func evaluateScheduleAndCallState() {
        let inCallNow = isInCallOrMicActive()
        let activeWin = isCurrentlyInActiveWindow()

        // Refresh static icon immediately on window/call transitions
        let tier = currentHeatTier()
        if tier <= 0 || inCallNow {
            statusItem?.button?.image = makeChiliIcon(heatTier: tier, pulseLevel: 0.0)
        }
        updateStatusLabel(inCall: inCallNow, activeWindow: activeWin, pulseLevel: CGFloat(pulsePhase))

        // Post-call deferred catch-up peek (~15s after Zoom/Mic call ends if RED > 0)
        if wasInCall && !inCallNow {
            postCallPeekWork?.cancel()
            if autoPopupEnabled && activeWin && redCount > 0 && appMode != "smriti_only" {
                let deferred = DispatchWorkItem { [weak self] in
                    self?.triggerPassiveAutoPeek(reason: "post-call-catchup")
                }
                postCallPeekWork = deferred
                DispatchQueue.main.asyncAfter(deadline: .now() + 15.0, execute: deferred)
            }
        }
        wasInCall = inCallNow

        guard autoPopupEnabled && activeWin && !inCallNow && appMode != "smriti_only" else { return }
        let now = Date().timeIntervalSince1970
        let sinceLastPeek = now - max(lastAutoPeekEpoch, lastUserClickEpoch)
        if sinceLastPeek >= effectiveAutoPeekIntervalSeconds() {
            triggerPassiveAutoPeek(reason: "scheduled-window")
        }
    }

    // Sleek Lacquered Cayenne / Bird's-Eye Red Chili (`🌶️`) Icon (slender S-taper, deep ruby-to-crimson lacquer, subtle breathing aura)
    private func makeChiliIcon(heatTier: Int = 0, pulseLevel: CGFloat = 0.0) -> NSImage {
        let size = NSSize(width: 19, height: 18)
        let img = NSImage(size: size, flipped: false) { _ in
            guard let ctx = NSGraphicsContext.current?.cgContext else { return false }
            NSGraphicsContext.current?.shouldAntialias = true

            let p = min(max(pulseLevel, 0.0), 1.0)
            let podAlpha: CGFloat = (heatTier < 0) ? 0.65 : 1.0
            let cTop: NSColor
            let cMid: NSColor
            let cDeep: NSColor
            let rimColor: NSColor

            func mix(_ a: CGFloat, _ b: CGFloat, _ t: CGFloat) -> CGFloat {
                return a + (b - a) * t
            }

            // Pure ruby-crimson palette (low green channel so it NEVER shifts orange/yellow like a habanero!)
            switch heatTier {
            case -1:
                // Off-hours calm ruby chili (0 REDs)
                cTop  = NSColor(displayP3Red: 0.88, green: 0.14, blue: 0.18, alpha: podAlpha)
                cMid  = NSColor(displayP3Red: 0.72, green: 0.06, blue: 0.10, alpha: podAlpha)
                cDeep = NSColor(displayP3Red: 0.46, green: 0.02, blue: 0.06, alpha: podAlpha)
                rimColor = NSColor(displayP3Red: 0.38, green: 0.02, blue: 0.05, alpha: 0.58)
            case 1:
                // Tier 1 (1-2 RED): Lacquered Crimson Breath
                cTop  = NSColor(displayP3Red: mix(0.94, 1.00, p), green: mix(0.12, 0.22, p), blue: mix(0.16, 0.22, p), alpha: 1.0)
                cMid  = NSColor(displayP3Red: mix(0.82, 0.96, p), green: mix(0.04, 0.09, p), blue: mix(0.08, 0.12, p), alpha: 1.0)
                cDeep = NSColor(displayP3Red: mix(0.52, 0.68, p), green: 0.01, blue: 0.05, alpha: 1.0)
                rimColor = NSColor(displayP3Red: mix(0.58, 0.92, p), green: mix(0.04, 0.12, p), blue: mix(0.08, 0.14, p), alpha: 0.96)
            case 2:
                // Tier 2 (3-5 RED or >=4h): Rich Ferrari-Red <-> Deep Ruby Pulse
                cTop  = NSColor(displayP3Red: mix(0.95, 1.00, p), green: mix(0.10, 0.25, p), blue: mix(0.15, 0.24, p), alpha: 1.0)
                cMid  = NSColor(displayP3Red: mix(0.84, 0.99, p), green: mix(0.03, 0.10, p), blue: mix(0.08, 0.13, p), alpha: 1.0)
                cDeep = NSColor(displayP3Red: mix(0.50, 0.72, p), green: 0.01, blue: 0.06, alpha: 1.0)
                rimColor = NSColor(displayP3Red: mix(0.62, 1.00, p), green: mix(0.04, 0.14, p), blue: mix(0.08, 0.16, p), alpha: 0.98)
            case 3:
                // Tier 3 (6+ RED or >=12h): Vivid Jewel-Ruby <-> Electric Crimson Pulse (zero yellow/orange)
                cTop  = NSColor(displayP3Red: mix(0.96, 1.00, p), green: mix(0.10, 0.28, p), blue: mix(0.16, 0.28, p), alpha: 1.0)
                cMid  = NSColor(displayP3Red: mix(0.84, 1.00, p), green: mix(0.03, 0.11, p), blue: mix(0.09, 0.15, p), alpha: 1.0)
                cDeep = NSColor(displayP3Red: mix(0.48, 0.76, p), green: 0.01, blue: 0.06, alpha: 1.0)
                rimColor = NSColor(displayP3Red: mix(0.66, 1.00, p), green: mix(0.05, 0.16, p), blue: mix(0.10, 0.18, p), alpha: 1.0)
            default:
                // Tier 0 (0 RED): Classic Sleek Cayenne Red
                cTop  = NSColor(displayP3Red: 0.96, green: 0.16, blue: 0.18, alpha: 1.0)
                cMid  = NSColor(displayP3Red: 0.84, green: 0.05, blue: 0.09, alpha: 1.0)
                cDeep = NSColor(displayP3Red: 0.54, green: 0.02, blue: 0.05, alpha: 1.0)
                rimColor = NSColor(displayP3Red: 0.48, green: 0.02, blue: 0.05, alpha: 0.92)
            }

            // Refined, understated breathing scale (`1.00x` -> `1.045x`) so the chili stays razor-sharp
            let scaleFactor: CGFloat = (heatTier >= 1) ? (1.0 + 0.045 * p) : 1.0
            ctx.saveGState()
            ctx.translateBy(x: 9.5, y: 9.0)
            ctx.scaleBy(x: scaleFactor, y: scaleFactor)
            ctx.translateBy(x: -9.5, y: -9.0)

            // Slender Curved Cayenne / Bird's-Eye Chili Pod (narrow shoulder -> concave upper arch -> long sharp upturned tip)
            let pod = NSBezierPath()
            pod.move(to: NSPoint(x: 13.7, y: 12.1))
            pod.curve(
                to: NSPoint(x: 11.4, y: 13.5),
                controlPoint1: NSPoint(x: 13.4, y: 13.2),
                controlPoint2: NSPoint(x: 12.4, y: 13.8)
            )
            // Concave upper back sweeping down to a fine pointed tip at bottom-left
            pod.curve(
                to: NSPoint(x: 1.9, y: 4.5),
                controlPoint1: NSPoint(x: 9.2, y: 11.0),
                controlPoint2: NSPoint(x: 5.5, y: 5.4)
            )
            // Razor-sharp upturned chili tip
            pod.curve(
                to: NSPoint(x: 2.5, y: 3.6),
                controlPoint1: NSPoint(x: 1.5, y: 4.3),
                controlPoint2: NSPoint(x: 1.8, y: 3.6)
            )
            // Sleek convex lower belly sweeping up to the calyx shoulder
            pod.curve(
                to: NSPoint(x: 14.0, y: 10.5),
                controlPoint1: NSPoint(x: 6.9, y: 3.1),
                controlPoint2: NSPoint(x: 12.6, y: 6.4)
            )
            pod.curve(
                to: NSPoint(x: 13.7, y: 12.1),
                controlPoint1: NSPoint(x: 14.2, y: 11.1),
                controlPoint2: NSPoint(x: 14.0, y: 11.7)
            )
            pod.close()

            // Subtle ruby aura behind the pod on pulse (no fat orange stroke)
            if heatTier >= 1 && p > 0.05 {
                ctx.saveGState()
                let glowAlpha = (0.14 + 0.42 * p) * (heatTier >= 3 ? 1.0 : 0.82)
                ctx.setShadow(
                    offset: .zero,
                    blur: 1.5 + 2.4 * p,
                    color: NSColor(displayP3Red: 1.0, green: 0.06, blue: 0.14, alpha: glowAlpha).cgColor
                )
                NSColor(displayP3Red: 0.96, green: 0.08, blue: 0.14, alpha: 0.22 + 0.36 * p).setFill()
                pod.fill()
                ctx.restoreGState()
            }

            ctx.saveGState()
            pod.addClip()
            let colorSpace = CGColorSpace(name: CGColorSpace.displayP3) ?? CGColorSpaceCreateDeviceRGB()
            let colors = [cTop.cgColor, cMid.cgColor, cDeep.cgColor] as CFArray
            let locations: [CGFloat] = [0.0, 0.52, 1.0]
            if let grad = CGGradient(colorsSpace: colorSpace, colors: colors, locations: locations) {
                ctx.drawLinearGradient(
                    grad,
                    start: CGPoint(x: 11.5, y: 13.2),
                    end: CGPoint(x: 5.5, y: 3.2),
                    options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
                )
            }

            // Delicate lacquered specular highlight along the upper ridge
            let gloss = NSBezierPath()
            gloss.move(to: NSPoint(x: 11.4, y: 12.4))
            gloss.curve(
                to: NSPoint(x: 4.2, y: 5.0),
                controlPoint1: NSPoint(x: 9.2, y: 9.9),
                controlPoint2: NSPoint(x: 6.4, y: 6.2)
            )
            NSColor(calibratedWhite: 1.0, alpha: (heatTier < 0) ? 0.26 : (0.44 + 0.22 * p)).setStroke()
            gloss.lineWidth = 0.85
            gloss.lineCapStyle = .round
            gloss.stroke()
            ctx.restoreGState()

            rimColor.setStroke()
            pod.lineWidth = 0.65
            pod.stroke()

            // Sculpted botanical 3-prong green calyx cap + slender curved stem
            let stemAlpha: CGFloat = (heatTier < 0) ? 0.62 : 1.0
            let calyx = NSBezierPath()
            calyx.move(to: NSPoint(x: 11.1, y: 13.3))
            calyx.curve(
                to: NSPoint(x: 14.1, y: 10.6),
                controlPoint1: NSPoint(x: 12.4, y: 14.1),
                controlPoint2: NSPoint(x: 14.3, y: 12.3)
            )
            calyx.line(to: NSPoint(x: 12.6, y: 11.1))
            calyx.line(to: NSPoint(x: 12.0, y: 12.1))
            calyx.close()
            NSColor(displayP3Red: 0.13, green: 0.66, blue: 0.30, alpha: stemAlpha).setFill()
            calyx.fill()

            let stem = NSBezierPath()
            stem.move(to: NSPoint(x: 13.1, y: 12.6))
            stem.curve(
                to: NSPoint(x: 16.3, y: 15.8),
                controlPoint1: NSPoint(x: 13.6, y: 14.4),
                controlPoint2: NSPoint(x: 14.8, y: 15.6)
            )
            NSColor(displayP3Red: 0.16, green: 0.74, blue: 0.34, alpha: stemAlpha).setStroke()
            stem.lineWidth = 1.35
            stem.lineCapStyle = .round
            stem.stroke()

            ctx.restoreGState()
            return true
        }
        img.isTemplate = false
        return img
    }

    private func rebuildStatusItem() {
        if let existing = statusItem {
            NSStatusBar.system.removeStatusItem(existing)
            statusItem = nil
        }
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.autosaveName = "app.mirchi.menubar.item"
        item.isVisible = true
        if let btn = item.button {
            btn.image = makeChiliIcon(heatTier: currentHeatTier(), pulseLevel: 0.0)
            btn.imagePosition = .imageLeading
            btn.target = self
            btn.action = #selector(handleStatusClick(_:))
            btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        statusItem = item
        updateStatusLabel()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            guard let self = self else { return }
            let winDesc: String
            if let f = self.statusItem?.button?.window?.frame {
                winDesc = "(\(Int(f.origin.x)),\(Int(f.origin.y)) \(Int(f.width))x\(Int(f.height)))"
                let ok = f.minX > 0 && f.minY >= 0 && f.width > 0 && f.height >= 18
                if ok {
                    self.lastHealthyStatusFrameEpoch = Date().timeIntervalSince1970
                }
                self.writeStatusHeartbeat(frame: f, healthy: ok, reason: ok ? "rebuilt_ok" : "rebuilt_pending")
            } else {
                winDesc = "nil"
                self.writeStatusHeartbeat(frame: nil, healthy: false, reason: "rebuilt_nil_window")
            }
            fputs("[mirchi-bar] statusItem window=\(winDesc) mode=\(self.appMode) red=\(self.redCount) ack=\(self.ackCount)\n", stderr)
        }
    }

    private func updateStatusLabel(inCall: Bool? = nil, activeWindow: Bool? = nil, pulseLevel: CGFloat = 0.0) {
        guard let btn = statusItem?.button else { return }
        if appMode == "smriti_only" {
            btn.attributedTitle = NSAttributedString(string: " ☀")
            btn.toolTip = "Mirchi (Smriti Focus Mode) · \(smritiOpenCount) open tasks in स्मृति"
            return
        }
        let callFlag = inCall ?? isInCallOrMicActive()
        let winFlag = activeWindow ?? isCurrentlyInActiveWindow()
        let schedNote = callFlag
            ? " · 🎙 Call Guard ON (auto-peek & flash paused)"
            : (winFlag ? " · ⏰ Active window (\(activeWindowsSpec))" : " · 🌙 Off-hours (\(activeWindowsSpec))")
        if redCount > 0 {
            let p = min(max(pulseLevel, 0.0), 1.0)
            let countColor = callFlag
                ? NSColor.labelColor
                : NSColor(displayP3Red: 0.90 + 0.10 * p, green: 0.10 + 0.08 * p, blue: 0.16 + 0.06 * p, alpha: 0.88 + 0.12 * p)
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 12.0, weight: .semibold),
                .foregroundColor: countColor,
            ]
            btn.attributedTitle = NSAttributedString(string: " \(redCount)", attributes: attrs)
            let ageStr = oldestRedHours >= 0.5 ? String(format: " · oldest %.1fh", oldestRedHours) : ""
            btn.toolTip = "Mirchi 🌶️ — Scoville-graded Slack & email, because \"quick question\" rarely is. · \(redCount) RED needing you\(ageStr) · \(ackCount) ready for +1 ACK\(schedNote)"
        } else if ackCount > 0 {
            btn.attributedTitle = NSAttributedString(
                string: " ·\(ackCount)",
                attributes: [.font: NSFont.monospacedDigitSystemFont(ofSize: 12.0, weight: .semibold)]
            )
            btn.toolTip = "Mirchi 🌶️ — Scoville-graded Slack & email, because \"quick question\" rarely is. · 0 RED · \(ackCount) ready for +1 ACK\(schedNote)"
        } else {
            btn.attributedTitle = NSAttributedString(string: "")
            btn.toolTip = "Mirchi 🌶️ — Scoville-graded Slack & email, because \"quick question\" rarely is. · Zero fires!\(schedNote)"
        }
    }

    private func ensureWebViewLoaded() {
        if let currentURL = webView.url, currentURL.host == "127.0.0.1" {
            // Keep existing loaded state snappy; trigger live refresh in JS (and reset sticky Muted/Done filter so re-opening always shows Open items!)
            webView.evaluateJavaScript("if (window.resetMirchiToOpenView) window.resetMirchiToOpenView(); if (window.loadMirchiRadar && window.MirchiAppState && window.MirchiAppState.appMode !== 'smriti_only') window.loadMirchiRadar(false); if (window.notifySmritiIframeRefresh) window.notifySmritiIframeRefresh();", completionHandler: nil)
        } else {
            webView.load(URLRequest(url: serverURL))
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in
            guard let self = self else { return }
            self.webView.evaluateJavaScript("document.body ? document.body.children.length : 0") { result, error in
                let count = (result as? Int) ?? 0
                if error != nil || count == 0 {
                    self.webView.load(URLRequest(url: self.serverURL))
                }
            }
        }
    }

    // ── Native Detachable Floating Smriti Sticky NSPanel (Always-on-Top across Spaces) ──

    private func ensureFloatingStickyPanel() -> NSPanel {
        if let existing = stickyPanel {
            return existing
        }
        let w: CGFloat = 790
        let h: CGFloat = 620
        let sf = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let origin = NSPoint(x: max(40, sf.maxX - w - 48), y: max(60, sf.maxY - h - 42))

        let panel = NSPanel(
            contentRect: NSRect(origin: origin, size: NSSize(width: w, height: h)),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.title = "🌶️ Mirchi · स्मृति / Smriti Sticky"
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.delegate = self

        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []
        let wv = WKWebView(frame: .zero, configuration: cfg)
        wv.uiDelegate = stickyDelegate
        wv.navigationDelegate = stickyDelegate
        wv.translatesAutoresizingMaskIntoConstraints = false
        stickyDelegate.onWebContentTerminated = { [weak self] in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                guard let self = self else { return }
                self.stickyWebView?.load(URLRequest(url: self.smritiURL))
            }
        }

        if let cv = panel.contentView {
            cv.addSubview(wv)
            NSLayoutConstraint.activate([
                wv.leadingAnchor.constraint(equalTo: cv.leadingAnchor),
                wv.trailingAnchor.constraint(equalTo: cv.trailingAnchor),
                wv.topAnchor.constraint(equalTo: cv.topAnchor),
                wv.bottomAnchor.constraint(equalTo: cv.bottomAnchor),
            ])
        }
        wv.load(URLRequest(url: smritiURL))
        stickyWebView = wv
        stickyPanel = panel
        return panel
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if sender === stickyPanel || sender === fullWindow {
            sender.orderOut(nil)
            return false
        }
        return true
    }

    // ── Native Freely-Resizable Desktop NSWindow (with macOS Green Zoom / Fullscreen Button & Frame Autosave) ──

    private func ensureResizableWindow() -> NSWindow {
        if let existing = fullWindow {
            return existing
        }
        let sf = (statusItem?.button?.window?.screen ?? NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let w: CGFloat = min(1320, floor(sf.width * 0.88))
        let h: CGFloat = min(840, floor(sf.height * 0.86))
        let origin = NSPoint(x: sf.minX + floor((sf.width - w) / 2.0), y: sf.minY + floor((sf.height - h) / 2.0))

        let win = NSWindow(
            contentRect: NSRect(origin: origin, size: NSSize(width: w, height: h)),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win.minSize = NSSize(width: 620, height: 480)
        win.isReleasedWhenClosed = false
        win.title = "🌶️ Mirchi — Scoville-graded Slack & email"
        win.collectionBehavior = [.fullScreenPrimary, .managed]
        win.setFrameAutosaveName("app.mirchi.desktop.window")
        win.delegate = self

        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.userContentController.add(fullDelegate, name: "mirchiNative")
        let wv = WKWebView(frame: .zero, configuration: cfg)
        wv.uiDelegate = fullDelegate
        wv.navigationDelegate = fullDelegate
        wv.translatesAutoresizingMaskIntoConstraints = false
        fullDelegate.onWebContentTerminated = { [weak self] in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                guard let self = self else { return }
                self.fullWebView?.load(URLRequest(url: self.fullWindowURL))
            }
        }
        fullDelegate.onToggleFloatingSmriti = { [weak self] in
            self?.toggleFloatingSmritiAction()
        }
        fullDelegate.onToggleResizableWindow = { [weak self] in
            self?.fullWindow?.zoom(nil)
        }

        if let cv = win.contentView {
            cv.addSubview(wv)
            NSLayoutConstraint.activate([
                wv.leadingAnchor.constraint(equalTo: cv.leadingAnchor),
                wv.trailingAnchor.constraint(equalTo: cv.trailingAnchor),
                wv.topAnchor.constraint(equalTo: cv.topAnchor),
                wv.bottomAnchor.constraint(equalTo: cv.bottomAnchor),
            ])
        }
        wv.load(URLRequest(url: fullWindowURL))
        fullWebView = wv
        fullWindow = win
        return win
    }

    @objc private func toggleResizableWindowAction() {
        let win = ensureResizableWindow()
        if win.isVisible && win.isKeyWindow {
            win.orderOut(nil)
        } else {
            if popover.isShown {
                closePopoverCleanly()
            }
            if fullWebView?.url == nil {
                fullWebView?.load(URLRequest(url: fullWindowURL))
            } else {
                fullWebView?.evaluateJavaScript("if (window.loadMirchiRadar) window.loadMirchiRadar(false); if (window.loadNativeSmriti) window.loadNativeSmriti(false);", completionHandler: nil)
            }
            win.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    @objc private func setSizeCompactAction() {
        webView.evaluateJavaScript("if (window.setMirchiSizePreset) window.setMirchiSizePreset('compact');", completionHandler: nil)
    }

    @objc private func setSizeLargeAction() {
        webView.evaluateJavaScript("if (window.setMirchiSizePreset) window.setMirchiSizePreset('large');", completionHandler: nil)
    }

    @objc private func setSizeMaxAction() {
        webView.evaluateJavaScript("if (window.setMirchiSizePreset) window.setMirchiSizePreset('max');", completionHandler: nil)
    }

    @objc private func toggleFloatingSmritiAction() {
        let panel = ensureFloatingStickyPanel()
        if panel.isVisible {
            panel.orderOut(nil)
        } else {
            if popover.isShown {
                closePopoverCleanly()
            }
            if stickyWebView?.url == nil {
                stickyWebView?.load(URLRequest(url: smritiURL))
            } else {
                stickyWebView?.evaluateJavaScript("if (window.loadNativeSmriti) window.loadNativeSmriti(true);", completionHandler: nil)
            }
            panel.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    @objc private func handleStatusClick(_ sender: NSStatusBarButton) {
        guard let event = NSApp.currentEvent else { return }
        if event.type == .rightMouseUp {
            showContextMenu(sender)
            return
        }
        autoClosePeekWork?.cancel()
        isPassivePeekOpen = false
        lastUserClickEpoch = Date().timeIntervalSince1970
        if popover.isShown {
            closePopoverCleanly()
        } else {
            ensureWebViewLoaded()
            popover.show(relativeTo: sender.bounds, of: sender, preferredEdge: .minY)
            installOutsideClickMonitor()
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    private func showContextMenu(_ sender: NSStatusBarButton) {
        let menu = NSMenu()
        menu.addItem(NSMenuItem(title: "Open Mirchi 🌶️ Popover", action: #selector(openPanelAction), keyEquivalent: ""))

        let deskTitle = (fullWindow?.isVisible == true) ? "Hide Resizable Desktop Window" : "⧉ Open Resizable Desktop Window (Full Screen Ready)"
        menu.addItem(NSMenuItem(title: deskTitle, action: #selector(toggleResizableWindowAction), keyEquivalent: "w"))

        let stickyTitle = (stickyPanel?.isVisible == true) ? "Hide Floating स्मृति Sticky Window" : "📌 Pop Out Floating स्मृति Sticky Window"
        menu.addItem(NSMenuItem(title: stickyTitle, action: #selector(toggleFloatingSmritiAction), keyEquivalent: "s"))
        menu.addItem(NSMenuItem.separator())

        menu.addItem(NSMenuItem(title: "Popover Size: S · Compact (680×570)", action: #selector(setSizeCompactAction), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "Popover Size: L · Large (960×740)", action: #selector(setSizeLargeAction), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "Popover Size: MAX · Large Screen (94% Display)", action: #selector(setSizeMaxAction), keyEquivalent: ""))
        menu.addItem(NSMenuItem.separator())

        let mMirchi = NSMenuItem(title: "Mode: 🌶️ Mirchi Only (Radar Only)", action: #selector(switchModeMirchiOnlyAction), keyEquivalent: "1")
        mMirchi.state = (appMode == "mirchi_only") ? .on : .off
        menu.addItem(mMirchi)

        let mBoth = NSMenuItem(title: "Mode: 🌶️ + Smriti (Side-by-Side)", action: #selector(switchModeBothAction), keyEquivalent: "2")
        mBoth.state = (appMode == "mirchi_smriti") ? .on : .off
        menu.addItem(mBoth)

        let mSmriti = NSMenuItem(title: "Mode: ☀ Smriti Only (Action Scratchpad)", action: #selector(switchModeSmritiOnlyAction), keyEquivalent: "3")
        mSmriti.state = (appMode == "smriti_only") ? .on : .off
        menu.addItem(mSmriti)

        menu.addItem(NSMenuItem.separator())
        let callNow = isInCallOrMicActive()
        let winNow = isCurrentlyInActiveWindow()
        let statusStr = callNow
            ? "🎙 Call Guard Active (Mic/Zoom detected)"
            : (winNow ? "⏰ Active Window (\(activeWindowsSpec))" : "🌙 Off-Hours Quiet (\(activeWindowsSpec))")
        let schedInfo = NSMenuItem(title: statusStr, action: nil, keyEquivalent: "")
        schedInfo.isEnabled = false
        menu.addItem(schedInfo)

        let autoItem = NSMenuItem(title: "Auto-Peek in Active Windows (every ~\(autoPopupIntervalMinutes)m)", action: #selector(toggleAutoPopupAction), keyEquivalent: "a")
        autoItem.state = autoPopupEnabled ? .on : .off
        menu.addItem(autoItem)

        let guardItem = NSMenuItem(title: "Pause Auto-Peek & Flash on Zoom / Mic", action: #selector(toggleCallGuardAction), keyEquivalent: "m")
        guardItem.state = deferOnZoomOrMic ? .on : .off
        menu.addItem(guardItem)

        menu.addItem(NSMenuItem.separator())
        let updTitle = updateAvailable
            ? "⬆ Update Available (\(max(1, updateBehindCount)) new) — Click to Install Now"
            : "⬆ Update Mirchi Software (Pull Latest)"
        menu.addItem(NSMenuItem(title: updTitle, action: #selector(triggerSoftwareUpdateAction), keyEquivalent: "u"))
        menu.addItem(NSMenuItem(title: "Scan Slack & Email Now", action: #selector(triggerScanAction), keyEquivalent: "r"))
        menu.addItem(NSMenuItem(title: "📖 Open User Guide (/guide)", action: #selector(openGuideAction), keyEquivalent: "g"))
        menu.addItem(NSMenuItem(title: "📄 Open PDF Guide (/guide.pdf)", action: #selector(openGuidePDFAction), keyEquivalent: "p"))
        menu.addItem(NSMenuItem(title: "🎬 Open Big Splash Demo & Architecture Deck", action: #selector(openDeckAction), keyEquivalent: "d"))
        menu.addItem(NSMenuItem(title: "⚙ Setup & Clean Uninstall Instructions…", action: #selector(openSetupUninstallAction), keyEquivalent: ","))
        menu.addItem(NSMenuItem(title: "Open Full View in Browser", action: #selector(openBrowserAction), keyEquivalent: "o"))
        menu.addItem(NSMenuItem(title: "Reload WebView Panel", action: #selector(forceReloadAction), keyEquivalent: "R"))
        menu.addItem(NSMenuItem.separator())
        menu.addItem(NSMenuItem(title: "Quit Mirchi", action: #selector(quitAction), keyEquivalent: "q"))
        statusItem?.menu = menu
        sender.performClick(nil)
        statusItem?.menu = nil
    }

    private func saveSchedulePatch(_ patch: [String: Any]) {
        guard let url = URL(string: "http://127.0.0.1:\(serverPort)/api/settings"),
              let body = try? JSONSerialization.data(withJSONObject: patch) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            DispatchQueue.main.async {
                self?.pollHealthBadge()
            }
        }.resume()
    }

    @objc private func toggleAutoPopupAction() {
        autoPopupEnabled.toggle()
        saveSchedulePatch(["auto_popup_enabled": autoPopupEnabled])
        evaluateScheduleAndCallState()
    }

    @objc private func toggleCallGuardAction() {
        deferOnZoomOrMic.toggle()
        saveSchedulePatch(["defer_on_zoom_or_mic": deferOnZoomOrMic])
        evaluateScheduleAndCallState()
    }

    private func setAppMode(_ mode: String) {
        appMode = mode
        updateStatusLabel()
        guard let url = URL(string: "http://127.0.0.1:\(serverPort)/api/mode") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = "{\"app_mode\":\"\(mode)\"}".data(using: .utf8)
        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            DispatchQueue.main.async {
                self?.webView.evaluateJavaScript("if (window.applyMirchiLayout) window.applyMirchiLayout('\(mode)', null, false);", completionHandler: nil)
                self?.pollHealthBadge()
            }
        }.resume()
    }

    @objc private func switchModeMirchiOnlyAction() {
        setAppMode("mirchi_only")
    }

    @objc private func switchModeBothAction() {
        setAppMode("mirchi_smriti")
    }

    @objc private func switchModeSmritiOnlyAction() {
        setAppMode("smriti_only")
    }

    @objc private func openPanelAction() {
        guard let btn = statusItem?.button else { return }
        autoClosePeekWork?.cancel()
        isPassivePeekOpen = false
        lastUserClickEpoch = Date().timeIntervalSince1970
        ensureWebViewLoaded()
        popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
        installOutsideClickMonitor()
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func forceReloadAction() {
        webView.load(URLRequest(url: serverURL))
    }

    @objc private func openBrowserAction() {
        NSWorkspace.shared.open(serverURL)
    }

    @objc private func openDeckAction() {
        NSWorkspace.shared.open(deckURL)
    }

    @objc private func openGuideAction() {
        NSWorkspace.shared.open(guideURL)
    }

    @objc private func openGuidePDFAction() {
        NSWorkspace.shared.open(guidePDFURL)
    }

    @objc private func openSetupUninstallAction() {
        openPanelAction()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            self?.webView.evaluateJavaScript("if (window.openMirchiSetupModal) window.openMirchiSetupModal(false, 'uninstall');", completionHandler: nil)
        }
    }

    @objc private func triggerSoftwareUpdateAction() {
        openPanelAction()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            self?.webView.evaluateJavaScript("if (window.triggerMirchiSoftwareUpdate) window.triggerMirchiSoftwareUpdate();", completionHandler: nil)
        }
    }

    @objc private func triggerScanAction() {
        guard let url = URL(string: "http://127.0.0.1:\(serverPort)/api/mirchi/scan") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = "{\"lookback_days\":14,\"force_full\":true}".data(using: .utf8)
        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            DispatchQueue.main.async {
                self?.pollHealthBadge()
                if self?.popover.isShown == true {
                    self?.webView.reload()
                }
            }
        }.resume()
    }

    @objc private func quitAction() {
        NSApp.terminate(nil)
    }

    private func pollHealthBadge() {
        guard let url = URL(string: "http://127.0.0.1:\(serverPort)/api/health") else { return }
        URLSession.shared.dataTask(with: url) { [weak self] data, _, _ in
            guard let self = self,
                  let data = data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let counts = obj["counts"] as? [String: Any] else { return }
            let colors = obj["council_colors"] as? [String: Any]
            let thermal = obj["thermal"] as? [String: Any]
            let sched = obj["schedule"] as? [String: Any]
            let r = (thermal?["red_count"] as? Int)
                ?? (colors?["RED"] as? Int)
                ?? (counts["UNRESOLVED_DIRECT"] as? Int)
                ?? 0
            let leadR = thermal?["lead_red_count"] as? Int ?? 0
            let oldestH = (thermal?["oldest_red_hours"] as? Double)
                ?? Double(thermal?["oldest_red_hours"] as? Int ?? 0)
            let a = counts["DELEGATED_NEEDS_ACK"] as? Int ?? 0
            let mode = obj["app_mode"] as? String ?? "mirchi_only"
            let sm = obj["smriti"] as? [String: Any]
            let smOpen = sm?["open_tasks"] as? Int ?? 0
            let upd = obj["update"] as? [String: Any]
            let updAvail = upd?["update_available"] as? Bool ?? false
            let updBehind = upd?["behind_count"] as? Int ?? 0

            let autoEn = sched?["auto_popup_enabled"] as? Bool ?? self.autoPopupEnabled
            let autoMins = sched?["auto_popup_interval_minutes"] as? Int ?? self.autoPopupIntervalMinutes
            let winSpec = sched?["active_windows"] as? String ?? self.activeWindowsSpec
            let wkOnly = sched?["weekdays_only"] as? Bool ?? self.weekdaysOnly
            let zoomGuard = sched?["defer_on_zoom_or_mic"] as? Bool ?? self.deferOnZoomOrMic

            DispatchQueue.main.async {
                let prevTier = self.currentHeatTier()
                self.redCount = r
                self.leadRedCount = leadR
                self.oldestRedHours = oldestH
                self.ackCount = a
                self.appMode = mode
                self.smritiOpenCount = smOpen
                self.updateAvailable = updAvail
                self.updateBehindCount = updBehind
                self.autoPopupEnabled = autoEn
                self.autoPopupIntervalMinutes = max(10, autoMins)
                if !winSpec.trimmingCharacters(in: .whitespaces).isEmpty {
                    self.activeWindowsSpec = winSpec
                }
                self.weekdaysOnly = wkOnly
                self.deferOnZoomOrMic = zoomGuard
                let newTier = self.currentHeatTier()
                if newTier != prevTier || newTier <= 0 {
                    self.statusItem?.button?.image = self.makeChiliIcon(heatTier: newTier, pulseLevel: CGFloat(self.pulsePhase))
                }
                self.updateStatusLabel(pulseLevel: CGFloat(self.pulsePhase))
            }
        }.resume()
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
