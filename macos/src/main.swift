import Cocoa
import WebKit
import Foundation

let kServerPort: Int = Int(ProcessInfo.processInfo.environment["TASK_INBOX_PORT"] ?? "") ?? 18499
let kBaseURL = "http://127.0.0.1:\(kServerPort)"
let kPluginRoot = (
    ProcessInfo.processInfo.environment["TASK_INBOX_ROOT"]
    ?? ("~/.gemini/config/plugins/task-inbox" as NSString).expandingTildeInPath
)

func resolvePythonBin() -> String {
    let fm = FileManager.default
    if let envPy = ProcessInfo.processInfo.environment["TASK_INBOX_PYTHON"], !envPy.isEmpty, fm.isExecutableFile(atPath: envPy) {
        return envPy
    }
    let candidates = [
        "\(kPluginRoot)/.venv/bin/python3",
        "/opt/homebrew/bin/python3",
        "/usr/local/bin/python3",
        "/usr/bin/python3",
    ]
    for path in candidates {
        if fm.isExecutableFile(atPath: path) {
            return path
        }
    }
    return "/usr/bin/env"
}

// MARK: - Floating Circular FAB View (draggable + badge + click-to-toggle)

class FabView: NSView {
    var needCount: Int = 0 { didSet { needsDisplay = true } }
    var pendingCount: Int = 0 { didSet { needsDisplay = true } }
    var runningCount: Int = 0 { didSet { needsDisplay = true } }
    var isExpanded: Bool = false { didSet { needsDisplay = true } }
    var isHovered: Bool = false { didSet { needsDisplay = true } }

    var onToggle: (() -> Void)?
    var onRightClick: ((NSEvent) -> Void)?
    var onDragFinished: (() -> Void)?

    private var dragStartScreen: NSPoint = .zero
    private var windowStartOrigin: NSPoint = .zero
    private var didDrag: Bool = false
    private var trackingArea: NSTrackingArea?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let ta = trackingArea { removeTrackingArea(ta) }
        trackingArea = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .activeAlways],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(trackingArea!)
    }

    override func mouseEntered(with event: NSEvent) {
        isHovered = true
        NSCursor.pointingHand.set()
    }

    override func mouseExited(with event: NSEvent) {
        isHovered = false
        NSCursor.arrow.set()
    }

    override func mouseDown(with event: NSEvent) {
        dragStartScreen = NSEvent.mouseLocation
        windowStartOrigin = window?.frame.origin ?? .zero
        didDrag = false
    }

    override func mouseDragged(with event: NSEvent) {
        guard let win = window else { return }
        let cur = NSEvent.mouseLocation
        let dx = cur.x - dragStartScreen.x
        let dy = cur.y - dragStartScreen.y
        if hypot(dx, dy) > 4.5 {
            didDrag = true
        }
        if didDrag {
            let newOrigin = NSPoint(x: windowStartOrigin.x + dx, y: windowStartOrigin.y + dy)
            win.setFrameOrigin(newOrigin)
        }
    }

    override func mouseUp(with event: NSEvent) {
        if didDrag {
            onDragFinished?()
        } else {
            onToggle?()
        }
    }

    override func rightMouseDown(with event: NSEvent) {
        onRightClick?(event)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(bounds)

        // Circle centered inside 62x62 view so badge & shadow never clip
        let circleSize: CGFloat = 46
        let cx = (bounds.width - circleSize) / 2.0
        let cy = (bounds.height - circleSize) / 2.0
        let circleRect = CGRect(x: cx, y: cy, width: circleSize, height: circleSize)

        // Outer halo ring: bright amber/orange when intervention is needed, green when running
        let hasNeed = needCount > 0
        if hasNeed {
            let ringRect = circleRect.insetBy(dx: -3.6, dy: -3.6)
            ctx.setStrokeColor(NSColor(calibratedRed: 0.98, green: 0.55, blue: 0.12, alpha: 0.95).cgColor)
            ctx.setLineWidth(3.0)
            ctx.strokeEllipse(in: ringRect)
        } else if runningCount > 0 {
            let ringRect = circleRect.insetBy(dx: -3.2, dy: -3.2)
            ctx.setStrokeColor(NSColor.systemGreen.withAlphaComponent(0.88).cgColor)
            ctx.setLineWidth(2.6)
            ctx.strokeEllipse(in: ringRect)
        }

        // Main button fill: orange when need > 0, blue when no intervention needed
        ctx.saveGState()
        ctx.setShadow(
            offset: CGSize(width: 0, height: -2),
            blur: 6,
            color: NSColor.black.withAlphaComponent(0.32).cgColor
        )
        let baseColor: NSColor
        if hasNeed {
            if isExpanded {
                baseColor = NSColor(calibratedRed: 0.88, green: 0.36, blue: 0.04, alpha: 0.98)
            } else if isHovered {
                baseColor = NSColor(calibratedRed: 0.98, green: 0.50, blue: 0.10, alpha: 0.98)
            } else {
                baseColor = NSColor(calibratedRed: 0.95, green: 0.44, blue: 0.06, alpha: 0.96)
            }
        } else {
            if isExpanded {
                baseColor = NSColor(calibratedRed: 0.11, green: 0.33, blue: 0.85, alpha: 0.98)
            } else if isHovered {
                baseColor = NSColor(calibratedRed: 0.18, green: 0.44, blue: 0.96, alpha: 0.98)
            } else {
                baseColor = NSColor(calibratedRed: 0.14, green: 0.39, blue: 0.92, alpha: 0.94)
            }
        }
        ctx.setFillColor(baseColor.cgColor)
        ctx.fillEllipse(in: circleRect)
        ctx.restoreGState()

        // Subtle inner border
        ctx.setStrokeColor(NSColor.white.withAlphaComponent(isExpanded ? 0.65 : 0.28).cgColor)
        ctx.setLineWidth(1.2)
        ctx.strokeEllipse(in: circleRect.insetBy(dx: 0.6, dy: 0.6))

        // Crisp inbox tray glyph inside circle
        ctx.saveGState()
        ctx.setStrokeColor(NSColor.white.cgColor)
        ctx.setLineWidth(2.0)
        ctx.setLineCap(.round)
        ctx.setLineJoin(.round)

        let midX = circleRect.midX
        let midY = circleRect.midY
        if isExpanded {
            // Draw small 'X' close glyph when panel is open
            let d: CGFloat = 6.5
            ctx.move(to: CGPoint(x: midX - d, y: midY - d))
            ctx.addLine(to: CGPoint(x: midX + d, y: midY + d))
            ctx.move(to: CGPoint(x: midX + d, y: midY - d))
            ctx.addLine(to: CGPoint(x: midX - d, y: midY + d))
            ctx.strokePath()
        } else {
            // Inbox tray outline
            let trayW: CGFloat = 18
            let trayH: CGFloat = 14
            let left = midX - trayW / 2
            let right = midX + trayW / 2
            let bottom = midY - trayH / 2
            let top = midY + trayH / 2
            let path = CGMutablePath()
            path.move(to: CGPoint(x: left + 2, y: top))
            path.addLine(to: CGPoint(x: right - 2, y: top))
            path.addLine(to: CGPoint(x: right, y: midY))
            path.addLine(to: CGPoint(x: right, y: bottom + 2))
            path.addLine(to: CGPoint(x: left, y: bottom + 2))
            path.addLine(to: CGPoint(x: left, y: midY))
            path.closeSubpath()
            ctx.addPath(path)
            ctx.strokePath()

            // Inner tray dip
            ctx.move(to: CGPoint(x: left, y: midY))
            ctx.addLine(to: CGPoint(x: midX - 3.5, y: midY))
            ctx.addLine(to: CGPoint(x: midX - 2, y: midY - 3))
            ctx.addLine(to: CGPoint(x: midX + 2, y: midY - 3))
            ctx.addLine(to: CGPoint(x: midX + 3.5, y: midY))
            ctx.addLine(to: CGPoint(x: right, y: midY))
            ctx.strokePath()
        }
        ctx.restoreGState()

        // Top-right badge: prioritize needCount when > 0, else pendingCount
        let badgeNum = hasNeed ? needCount : pendingCount
        if badgeNum > 0 {
            let text = badgeNum > 99 ? "99+" : "\(badgeNum)"
            let badgeH: CGFloat = 18
            let badgeW: CGFloat = max(18, CGFloat(text.count) * 7.5 + 8)
            let badgeRect = CGRect(
                x: circleRect.maxX - badgeW + 6,
                y: circleRect.maxY - badgeH + 6,
                width: badgeW,
                height: badgeH
            )
            let badgePath = CGPath(
                roundedRect: badgeRect,
                cornerWidth: badgeH / 2,
                cornerHeight: badgeH / 2,
                transform: nil
            )
            ctx.setFillColor((hasNeed ? NSColor(calibratedRed: 0.85, green: 0.15, blue: 0.10, alpha: 1.0) : NSColor.systemRed).cgColor)
            ctx.addPath(badgePath)
            ctx.fillPath()
            ctx.setStrokeColor(NSColor.white.cgColor)
            ctx.setLineWidth(1.5)
            ctx.addPath(badgePath)
            ctx.strokePath()

            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 10.5, weight: .bold),
                .foregroundColor: NSColor.white,
            ]
            let attrStr = NSAttributedString(string: text, attributes: attrs)
            let sz = attrStr.size()
            attrStr.draw(at: NSPoint(
                x: badgeRect.midX - sz.width / 2,
                y: badgeRect.midY - sz.height / 2 + 0.5
            ))
        }
    }
}

// MARK: - Non-activating floating panel for FAB so hovering/clicking feels crisp

class FabPanel: NSPanel {
    override var canBecomeKey: Bool { return false }
    override var canBecomeMain: Bool { return false }
}

// MARK: - Main App Delegate

class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKScriptMessageHandler {
    var statusItem: NSStatusItem!
    var fabPanel: FabPanel!
    var fabView: FabView!
    var mainPanel: NSPanel!
    var webView: WKWebView!
    var serverProcess: Process?
    var badgeTimer: Timer?
    var alwaysOnTop: Bool = true
    var showFab: Bool = true

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        setupMainMenu()
        ensureBackendRunning()
        setupStatusBar()
        setupFabBubble()
        setupMainPanel()
        startBadgePolling()

        // Start collapsed as just the floating circular button; preload WebView in background
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            self?.loadInboxURL()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        badgeTimer?.invalidate()
        if let proc = serverProcess, proc.isRunning {
            proc.terminate()
        }
    }

    // JS -> Native bridge: allows buttons like "去 AGY" to auto-collapse drawer cleanly
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let cmd = message.body as? String else { return }
        if cmd == "hide" {
            DispatchQueue.main.async { [weak self] in
                self?.hideMainPanel()
            }
        }
    }

    func setupMainMenu() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "收起悬浮板", action: #selector(hideMainPanel), keyEquivalent: "w")
        appMenu.addItem(withTitle: "退出 Task Inbox", action: #selector(quitApp), keyEquivalent: "q")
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

    func isBackendAlive() -> Bool {
        guard let url = URL(string: "\(kBaseURL)/api/badge") else { return false }
        let sem = DispatchSemaphore(value: 0)
        var ok = false
        var req = URLRequest(url: url)
        req.timeoutInterval = 0.6
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                ok = true
            }
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + 0.8)
        return ok
    }

    func ensureBackendRunning() {
        if isBackendAlive() { return }
        let script = "\(kPluginRoot)/server/http_server.py"
        let pyBin = resolvePythonBin()
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        if pyBin == "/usr/bin/env" {
            proc.arguments = ["python3", script, "--port", "\(kServerPort)"]
        } else {
            proc.arguments = [script, "--port", "\(kServerPort)"]
        }
        var env = ProcessInfo.processInfo.environment
        env["LANG"] = "en_US.UTF-8"
        env["LC_ALL"] = "en_US.UTF-8"
        let homeLocal = ("~/.local/bin" as NSString).expandingTildeInPath
        let curPath = env["PATH"] ?? "/usr/bin:/bin"
        env["PATH"] = "\(homeLocal):/opt/homebrew/bin:/usr/local/bin:\(curPath)"
        proc.environment = env
        proc.standardOutput = Pipe()
        proc.standardError = Pipe()
        do {
            try proc.run()
            serverProcess = proc
        } catch {
            NSLog("Failed to launch http_server.py: \(error)")
        }
    }

    func setupStatusBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            btn.title = "📥"
            btn.toolTip = "Task Inbox（左键展开/收起，右键菜单）"
            btn.target = self
            btn.action = #selector(statusItemClicked(_:))
            btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
    }

    func buildContextMenu() -> NSMenu {
        let menu = NSMenu()
        menu.addItem(withTitle: mainPanel.isVisible ? "收起悬浮板" : "展开悬浮板", action: #selector(toggleMainPanel), keyEquivalent: "")

        let fabToggle = NSMenuItem(title: "显示桌面悬浮小圆球", action: #selector(toggleFabVisibility), keyEquivalent: "")
        fabToggle.state = showFab ? .on : .off
        menu.addItem(fabToggle)

        let pinItem = NSMenuItem(title: "悬浮板始终置顶", action: #selector(toggleAlwaysOnTop), keyEquivalent: "")
        pinItem.state = alwaysOnTop ? .on : .off
        menu.addItem(pinItem)

        menu.addItem(withTitle: "重置小圆球到右侧", action: #selector(resetFabPosition), keyEquivalent: "")
        menu.addItem(withTitle: "刷新页面", action: #selector(reloadWeb), keyEquivalent: "r")
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "退出 Task Inbox", action: #selector(quitApp), keyEquivalent: "q")
        return menu
    }

    @objc func statusItemClicked(_ sender: NSStatusBarButton) {
        guard let event = NSApp.currentEvent else {
            toggleMainPanel()
            return
        }
        if event.type == .rightMouseUp || event.modifierFlags.contains(.control) {
            statusItem.menu = buildContextMenu()
            statusItem.button?.performClick(nil)
            statusItem.menu = nil
        } else {
            toggleMainPanel()
        }
    }

    func defaultFabOrigin() -> NSPoint {
        let screen = NSScreen.main ?? NSScreen.screens.first!
        let vf = screen.visibleFrame
        let size: CGFloat = 62
        return NSPoint(x: vf.maxX - size - 8, y: vf.midY + 40)
    }

    func setupFabBubble() {
        let size: CGFloat = 62
        let savedX = UserDefaults.standard.object(forKey: "fabX") as? Double
        let savedY = UserDefaults.standard.object(forKey: "fabY") as? Double
        var origin = defaultFabOrigin()
        if let sx = savedX, let sy = savedY {
            origin = NSPoint(x: sx, y: sy)
        }

        let rect = NSRect(origin: origin, size: NSSize(width: size, height: size))
        fabPanel = FabPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        fabPanel.isOpaque = false
        fabPanel.backgroundColor = .clear
        fabPanel.hasShadow = false
        fabPanel.level = .floating
        fabPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        fabPanel.hidesOnDeactivate = false

        fabView = FabView(frame: NSRect(x: 0, y: 0, width: size, height: size))
        fabView.onToggle = { [weak self] in
            self?.toggleMainPanel()
        }
        fabView.onDragFinished = { [weak self] in
            self?.snapFabToEdge()
        }
        fabView.onRightClick = { [weak self] event in
            guard let self = self else { return }
            let menu = self.buildContextMenu()
            NSMenu.popUpContextMenu(menu, with: event, for: self.fabView)
        }
        fabPanel.contentView = fabView
        fabPanel.orderFrontRegardless()
        snapFabToEdge(animated: false)
    }

    func snapFabToEdge(animated: Bool = true) {
        guard let screen = fabPanel.screen ?? NSScreen.main ?? NSScreen.screens.first else { return }
        let vf = screen.visibleFrame
        var f = fabPanel.frame
        let distLeft = abs(f.minX - vf.minX)
        let distRight = abs(vf.maxX - f.maxX)
        f.origin.x = (distLeft < distRight) ? (vf.minX + 6) : (vf.maxX - f.width - 6)
        f.origin.y = max(vf.minY + 12, min(vf.maxY - f.height - 12, f.origin.y))
        fabPanel.setFrame(f, display: true, animate: animated)
        UserDefaults.standard.set(Double(f.origin.x), forKey: "fabX")
        UserDefaults.standard.set(Double(f.origin.y), forKey: "fabY")
    }

    func panelFrameNextToFab() -> NSRect {
        let screen = fabPanel.screen ?? NSScreen.main ?? NSScreen.screens.first!
        let vf = screen.visibleFrame
        let w: CGFloat = min(450, vf.width * 0.34)
        let h: CGFloat = min(760, vf.height - 32)
        let fabF = fabPanel.frame
        let fabOnRight = fabF.midX >= vf.midX

        let x: CGFloat
        if fabOnRight {
            x = max(vf.minX + 12, fabF.minX - w - 8)
        } else {
            x = min(vf.maxX - w - 12, fabF.maxX + 8)
        }
        let y = max(vf.minY + 16, min(vf.maxY - h - 16, fabF.midY - h / 2))
        return NSRect(x: x, y: y, width: w, height: h)
    }

    func setupMainPanel() {
        let rect = panelFrameNextToFab()
        let style: NSWindow.StyleMask = [.titled, .closable, .resizable, .utilityWindow]
        mainPanel = NSPanel(contentRect: rect, styleMask: style, backing: .buffered, defer: false)
        mainPanel.title = "Task Inbox · AGY / Codex / WB"
        mainPanel.level = .floating
        mainPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        mainPanel.isFloatingPanel = true
        mainPanel.hidesOnDeactivate = false
        mainPanel.isReleasedWhenClosed = false
        mainPanel.delegate = self

        let contentController = WKUserContentController()
        contentController.add(self, name: "inboxBridge")

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        webView = WKWebView(frame: mainPanel.contentView!.bounds, configuration: config)
        webView.autoresizingMask = [.width, .height]
        mainPanel.contentView?.addSubview(webView)
    }

    func loadInboxURL() {
        if let url = URL(string: "\(kBaseURL)/") {
            webView.load(URLRequest(url: url))
        }
    }

    func showMainPanel() {
        mainPanel.setFrame(panelFrameNextToFab(), display: true, animate: false)
        mainPanel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        fabView.isExpanded = true
    }

    @objc func hideMainPanel() {
        mainPanel.orderOut(nil)
        fabView.isExpanded = false
    }

    @objc func toggleMainPanel() {
        if mainPanel.isVisible {
            hideMainPanel()
        } else {
            showMainPanel()
        }
    }

    @objc func toggleFabVisibility() {
        showFab.toggle()
        if showFab {
            fabPanel.orderFrontRegardless()
        } else {
            fabPanel.orderOut(nil)
        }
    }

    @objc func resetFabPosition() {
        var f = fabPanel.frame
        f.origin = defaultFabOrigin()
        fabPanel.setFrame(f, display: true, animate: true)
        snapFabToEdge(animated: true)
    }

    @objc func toggleAlwaysOnTop() {
        alwaysOnTop.toggle()
        mainPanel.level = alwaysOnTop ? .floating : .normal
        mainPanel.isFloatingPanel = alwaysOnTop
    }

    @objc func reloadWeb() {
        ensureBackendRunning()
        loadInboxURL()
    }

    @objc func quitApp() {
        NSApp.terminate(nil)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        hideMainPanel()
        return false
    }

    func startBadgePolling() {
        updateBadge()
        badgeTimer = Timer.scheduledTimer(withTimeInterval: 5.0, repeats: true) { [weak self] _ in
            self?.updateBadge()
        }
    }

    func updateBadge() {
        guard let url = URL(string: "\(kBaseURL)/api/badge") else { return }
        var req = URLRequest(url: url)
        req.timeoutInterval = 2.0
        URLSession.shared.dataTask(with: req) { [weak self] data, _, _ in
            guard let data = data,
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
            let need = json["need"] as? Int ?? 0
            let pending = json["pending"] as? Int ?? 0
            let running = json["running"] as? Int ?? 0
            var title = "📥"
            if need > 0 && pending > 0 {
                title = "🔐\(need) 📥\(pending)"
            } else if need > 0 {
                title = "🔐\(need)"
            } else if running > 0 && pending > 0 {
                title = "⚡\(running) 📥\(pending)"
            } else if running > 0 {
                title = "⚡\(running)"
            } else if pending > 0 {
                title = "📥 \(pending)"
            } else {
                title = "📥 ✓"
            }
            DispatchQueue.main.async {
                self?.statusItem.button?.title = title
                self?.fabView.needCount = need
                self?.fabView.pendingCount = pending
                self?.fabView.runningCount = running
            }
        }.resume()
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
