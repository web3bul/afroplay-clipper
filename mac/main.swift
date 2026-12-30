// AfroPlay Clipper for Mac: the program you open.
//
//  First time (or after a new version): shows the setup page and runs install.sh, which puts the app in
//  ~/Library/Application Support/AfroPlay Clipper. After that: starts the app's server quietly, shows the app
//  in this window, and stops the server when the window closes, unless a clip is still being made.
//
//  Also used by the app itself:   --pick            the normal "choose a file" window
//                                 --trash <path>    move something to the Trash
//  For tests:                     --install         run the setup without a window
//                                 --shot <png> <page>   open a page, save a picture of it, quit
import Cocoa
import WebKit

let NAME = "AfroPlay Clipper"
let VIDEO = ["mp4", "mov", "mkv", "webm", "m4v", "avi"]
let fm = FileManager.default
let args = Array(CommandLine.arguments.dropFirst())
let support = fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support")
let appDir = support.appendingPathComponent(NAME)
let resources = Bundle.main.resourceURL!
let VERSION = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "0"

// ---------------------------------------------------------------- small helpers
func installedVersion() -> String {
    ((try? String(contentsOf: appDir.appendingPathComponent("installed.txt"), encoding: .utf8)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
}

func port() -> Int {
    let text = (try? String(contentsOf: appDir.appendingPathComponent("config.yaml"), encoding: .utf8)) ?? ""
    if let r = text.range(of: #"(?m)^[ \t]+port:\s*\d+"#, options: .regularExpression),
       let n = Int(text[r].filter { $0.isNumber }) { return n }
    return 8765
}

/// The running app's answer to /api/version, or nil. Never call it on the main thread for long waits.
func serverInfo() -> [String: Any]? {
    var out: [String: Any]?
    let done = DispatchSemaphore(value: 0)
    var req = URLRequest(url: URL(string: "http://127.0.0.1:\(port())/api/version")!)
    req.timeoutInterval = 2
    let task = URLSession.shared.dataTask(with: req) { d, _, _ in
        if let d = d, let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any], o["pid"] != nil { out = o }
        done.signal()
    }
    task.resume()
    if done.wait(timeout: .now() + 3) == .timedOut { task.cancel() }
    return out
}

func stopServer(_ info: [String: Any]) {
    guard let pid = info["pid"] as? Int, pid > 1 else { return }
    kill(pid_t(pid), SIGTERM)
    for _ in 0..<20 { if kill(pid_t(pid), 0) != 0 { return }; usleep(100_000) }
    kill(pid_t(pid), SIGKILL)
}

func tail(_ url: URL, _ n: Int = 8) -> String {
    let t = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
    return t.trimmingCharacters(in: .whitespacesAndNewlines).components(separatedBy: "\n").suffix(n).joined(separator: "\n")
}

func installer(_ say: @escaping (Double, String) -> Void) -> Process {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/bash")
    p.arguments = [resources.appendingPathComponent("install.sh").path, resources.path, appDir.path, VERSION]
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = pipe
    var rest = Data()
    pipe.fileHandleForReading.readabilityHandler = { h in
        let d = h.availableData
        if d.isEmpty { h.readabilityHandler = nil; return }
        rest.append(d)
        while let i = rest.firstIndex(of: 10) {
            let line = String(decoding: rest[rest.startIndex..<i], as: UTF8.self)
            rest = Data(rest[rest.index(after: i)...])
            // "@@ 0.25 Getting the app's libraries"
            let parts = line.split(separator: " ", maxSplits: 2)
            if parts.count == 3, parts[0] == "@@", let f = Double(parts[1]) { say(f, String(parts[2])) }
        }
    }
    return p
}

// ---------------------------------------------------------------- the window
final class App: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKDownloadDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var setup: NSView?
    let bar = NSProgressIndicator(), message = NSTextField(wrappingLabelWithString: ""), body = NSTextField(wrappingLabelWithString: "")
    var button: NSButton!
    var installing: Process?
    var ready = false
    var saved: [ObjectIdentifier: URL] = [:]
    let shot: String? = args.first == "--shot" && args.count > 1 ? args[1] : nil
    let page: String = args.first == "--shot" && args.count > 2 ? args[2] : ""

    func applicationDidFinishLaunching(_ n: Notification) {
        makeMenu()
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = NAME
        window.minSize = NSSize(width: 760, height: 560)
        window.backgroundColor = NSColor(red: 0.047, green: 0.02, blue: 0.012, alpha: 1)
        window.appearance = NSAppearance(named: .darkAqua)
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("main")
        let c = WKWebViewConfiguration()
        c.preferences.isElementFullscreenEnabled = true
        web = WKWebView(frame: window.contentView!.bounds, configuration: c)
        web.autoresizingMask = [.width, .height]
        web.uiDelegate = self
        web.navigationDelegate = self
        web.underPageBackgroundColor = window.backgroundColor
        web.isHidden = true
        window.contentView!.addSubview(web)
        showSetup()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if installedVersion() == VERSION { startApp() }
        else if !installedVersion().isEmpty { install() }       // a newer version was opened: no need to ask again
    }

    func showSetup() {
        let title = NSTextField(labelWithString: NAME)
        title.font = .systemFont(ofSize: 28, weight: .bold)
        body.stringValue = "Turns long videos into short clips, ready to post. Free for 30 days.\n\nThe first time, it downloads Python, FFmpeg and the app's libraries, about 500 MB, from their official sources. This can take 10 to 20 minutes. You only do this once.\n\nYour videos stay on this Mac."
        body.font = .systemFont(ofSize: 14)
        message.font = .systemFont(ofSize: 13)
        message.textColor = .secondaryLabelColor
        message.isSelectable = true
        bar.isIndeterminate = false
        bar.minValue = 0
        bar.maxValue = 1
        bar.isHidden = true
        button = NSButton(title: "Set up", target: self, action: #selector(install))
        button.bezelStyle = .rounded
        button.controlSize = .large
        button.keyEquivalent = "\r"
        let s = NSStackView(views: [title, body, bar, message, button])
        s.orientation = .vertical
        s.alignment = .leading
        s.spacing = 16
        s.translatesAutoresizingMaskIntoConstraints = false
        window.contentView!.addSubview(s)
        NSLayoutConstraint.activate([
            s.centerXAnchor.constraint(equalTo: window.contentView!.centerXAnchor),
            s.centerYAnchor.constraint(equalTo: window.contentView!.centerYAnchor),
            s.widthAnchor.constraint(equalToConstant: 520), bar.widthAnchor.constraint(equalToConstant: 520)])
        setup = s
    }

    func fail(_ title: String, _ detail: String, retry: Selector) {
        body.stringValue = title
        message.stringValue = detail
        bar.isHidden = true
        button.title = "Try again"
        button.action = retry
        button.isHidden = false
    }

    @objc func install() {
        button.isHidden = true
        bar.isHidden = false
        bar.doubleValue = 0.01
        message.stringValue = "Getting ready"
        DispatchQueue.global().async {
            if let i = serverInfo() {                            // an older version is still running
                if i["busy"] as? Bool == true {
                    DispatchQueue.main.async { self.fail("A clip is still being made.", "Wait for it to finish, then press Try again.", retry: #selector(self.install)) }
                    return
                }
                stopServer(i)
            }
            let p = installer { f, m in DispatchQueue.main.async { self.bar.doubleValue = max(self.bar.doubleValue, f); self.message.stringValue = m } }
            DispatchQueue.main.async { self.installing = p }
            do { try p.run() } catch {
                DispatchQueue.main.async { self.fail("Setup couldn't start.", error.localizedDescription, retry: #selector(self.install)) }
                return
            }
            p.waitUntilExit()
            DispatchQueue.main.async {
                self.installing = nil
                if p.terminationStatus == 0 { self.startApp() }
                else { self.fail("Setup didn't finish.", tail(appDir.appendingPathComponent("setup.log"), 3) + "\n\nDetails are in setup.log. In Finder, choose Go > Go to Folder and paste:\n" + appDir.path, retry: #selector(self.install)) }
            }
        }
    }

    @objc func startApp() {
        button.isHidden = true
        bar.isHidden = true
        body.stringValue = "Starting…"
        message.stringValue = "The first start takes a little longer."
        DispatchQueue.global().async {
            let log = support.appendingPathComponent("AfroPlayClipper/app.log")
            if serverInfo() == nil {
                try? fm.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
                fm.createFile(atPath: log.path, contents: nil)
                let p = Process()
                p.executableURL = appDir.appendingPathComponent(".venv/bin/python")
                p.arguments = ["app.py", "--no-browser"]
                p.currentDirectoryURL = appDir
                var env = ProcessInfo.processInfo.environment
                env["PYTHONUNBUFFERED"] = "1"
                env["PYTHONIOENCODING"] = "utf-8"
                env["SSL_CERT_FILE"] = env["SSL_CERT_FILE"] ?? "/etc/ssl/cert.pem"
                env["CLIPPER_MAC_APP"] = Bundle.main.executablePath
                for k in ["PYTHONPATH", "PYTHONHOME"] { env.removeValue(forKey: k) }
                p.environment = env
                let out = try? FileHandle(forWritingTo: log)
                p.standardOutput = out
                p.standardError = out
                p.standardInput = FileHandle.nullDevice
                do { try p.run() } catch {
                    DispatchQueue.main.async { self.fail("The app couldn't start.", error.localizedDescription, retry: #selector(self.install)) }
                    return
                }
                let end = Date().addingTimeInterval(120)
                while serverInfo() == nil {
                    if !p.isRunning || Date() > end {
                        if p.isRunning { p.terminate() }
                        DispatchQueue.main.async { self.fail("The app stopped while starting.", tail(log), retry: #selector(self.startApp)) }
                        return
                    }
                    usleep(400_000)
                }
            }
            DispatchQueue.main.async {
                self.ready = true
                self.web.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port())/\(self.page)")!))
            }
        }
    }

    // ------------------------------------------------------------ closing
    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ s: NSApplication) -> NSApplication.TerminateReply {
        if let p = installing, p.isRunning {
            let a = NSAlert()
            a.messageText = "Setup isn't finished"
            a.informativeText = "If you quit now, it continues where it can the next time you open the app."
            a.addButton(withTitle: "Keep going")
            a.addButton(withTitle: "Quit")
            if a.runModal() == .alertFirstButtonReturn { window.makeKeyAndOrderFront(nil); return .terminateCancel }
            p.terminate()
            return .terminateNow
        }
        guard ready, let i = serverInfo() else { return .terminateNow }
        if i["busy"] as? Bool == true {
            let a = NSAlert()
            a.messageText = "A clip is still being made"
            a.informativeText = "It carries on in the background until it's finished. Open \(NAME) again to see it."
            a.runModal()
        } else { stopServer(i) }
        return .terminateNow
    }

    // ------------------------------------------------------------ the page
    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        setup?.isHidden = true
        web.isHidden = false
        window.makeFirstResponder(web)
        guard let shot = shot else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) {
            w.takeSnapshot(with: nil) { img, err in
                if let t = img?.tiffRepresentation, let png = NSBitmapImageRep(data: t)?.representation(using: .png, properties: [:]) {
                    try? png.write(to: URL(fileURLWithPath: shot))
                } else { print("no picture:", err?.localizedDescription ?? "") }
                NSApp.terminate(nil)
            }
        }
    }

    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        print("page error:", e.localizedDescription)
        web.isHidden = true
        setup?.isHidden = false
        fail("The app's page couldn't open.", e.localizedDescription, retry: #selector(startApp))
    }

    func isOurs(_ u: URL?) -> Bool { u?.host == "127.0.0.1" || ["about", "blob", "data"].contains(u?.scheme ?? "") }

    func openOutside(_ u: URL?) { if let u = u, u.scheme == "https" || u.scheme == "mailto" { NSWorkspace.shared.open(u) } }

    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if !isOurs(a.request.url) { openOutside(a.request.url); decisionHandler(.cancel) }
        else { decisionHandler(a.shouldPerformDownload ? .download : .allow) }
    }

    func webView(_ w: WKWebView, decidePolicyFor r: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(r.canShowMIMEType ? .allow : .download)
    }

    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if isOurs(a.request.url) { w.load(a.request) } else { openOutside(a.request.url) }
        return nil
    }

    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = m
        a.runModal()
        completionHandler()
    }

    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert()
        a.messageText = m
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        completionHandler(a.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ w: WKWebView, runOpenPanelWith p: WKOpenPanelParameters, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let o = NSOpenPanel()
        o.allowsMultipleSelection = p.allowsMultipleSelection
        o.beginSheetModal(for: window) { completionHandler($0 == .OK ? o.urls : nil) }
    }

    // ------------------------------------------------------------ downloads go to the Downloads folder
    func webView(_ w: WKWebView, navigationAction a: WKNavigationAction, didBecome d: WKDownload) { d.delegate = self }
    func webView(_ w: WKWebView, navigationResponse r: WKNavigationResponse, didBecome d: WKDownload) { d.delegate = self }

    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename name: String, completionHandler: @escaping (URL?) -> Void) {
        let folder = fm.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let base = (name as NSString).deletingPathExtension, ext = (name as NSString).pathExtension
        var to = folder.appendingPathComponent(name), n = 2
        while fm.fileExists(atPath: to.path) { to = folder.appendingPathComponent("\(base) \(n)" + (ext.isEmpty ? "" : ".\(ext)")); n += 1 }
        saved[ObjectIdentifier(d)] = to
        completionHandler(to)
    }

    func downloadDidFinish(_ d: WKDownload) {
        if let u = saved.removeValue(forKey: ObjectIdentifier(d)) { NSWorkspace.shared.activateFileViewerSelecting([u]) }
    }

    func download(_ d: WKDownload, didFailWithError e: Error, resumeData: Data?) {
        saved.removeValue(forKey: ObjectIdentifier(d))
        let a = NSAlert()
        a.messageText = "The file couldn't be saved"
        a.informativeText = e.localizedDescription
        a.runModal()
    }

    // ------------------------------------------------------------ menu (without an Edit menu, paste doesn't work)
    @objc func reload() { if ready { web.reload() } }

    func makeMenu() {
        let main = NSMenu()
        func add(_ title: String, _ items: [(String, Selector?, String)]) {
            let m = NSMenu(title: title)
            for (t, a, k) in items { m.addItem(t == "-" ? .separator() : NSMenuItem(title: t, action: a, keyEquivalent: k)) }
            let i = NSMenuItem()
            i.submenu = m
            main.addItem(i)
        }
        add(NAME, [("About \(NAME)", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""), ("-", nil, ""),
                   ("Hide \(NAME)", #selector(NSApplication.hide(_:)), "h"), ("Quit \(NAME)", #selector(NSApplication.terminate(_:)), "q")])
        add("Edit", [("Undo", Selector(("undo:")), "z"), ("Redo", Selector(("redo:")), "Z"), ("-", nil, ""),
                     ("Cut", #selector(NSText.cut(_:)), "x"), ("Copy", #selector(NSText.copy(_:)), "c"),
                     ("Paste", #selector(NSText.paste(_:)), "v"), ("Select All", #selector(NSText.selectAll(_:)), "a")])
        add("View", [("Reload", #selector(reload), "r")])
        add("Window", [("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"), ("Close", #selector(NSWindow.performClose(_:)), "w")])
        NSApp.mainMenu = main
    }
}

// ---------------------------------------------------------------- start
switch args.first {
case "--trash":
    guard args.count == 2 else { exit(2) }
    do { try fm.trashItem(at: URL(fileURLWithPath: args[1]), resultingItemURL: nil); exit(0) } catch { print(error.localizedDescription); exit(1) }
case "--pick":
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let p = NSOpenPanel()
    p.message = "Choose a video"
    p.allowedFileTypes = VIDEO
    p.level = .modalPanel
    app.activate(ignoringOtherApps: true)
    if p.runModal() == .OK, let u = p.url { print(u.path) }
    exit(0)
case "--install":
    let p = installer { f, m in print(String(format: "%3.0f%%  %@", f * 100, m)); fflush(stdout) }
    do { try p.run() } catch { print(error.localizedDescription); exit(1) }
    p.waitUntilExit()
    exit(p.terminationStatus)
default:
    // opened a second time from another place: show the one that's already open
    let others = NSRunningApplication.runningApplications(withBundleIdentifier: Bundle.main.bundleIdentifier ?? "").filter { $0 != .current && $0.activationPolicy == .regular }
    if let o = others.first { o.activate(options: []); exit(0) }
    let app = NSApplication.shared, delegate = App()
    app.setActivationPolicy(.regular)
    app.delegate = delegate
    app.run()
}
