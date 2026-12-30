import AppKit
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var window: NSWindow?
    private var controller: WebController?
    private var server: ServerProcess?
    private var didStart = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let selftest = ProcessInfo.processInfo.environment["BIRD_TAGGER_SELFTEST"] == "1"
        buildMenu()

        let controller = WebController()
        self.controller = controller
        controller.onReady = { [weak self] in
            guard let self = self else { return }
            if selftest { self.runSelfTest() }
        }
        controller.onFailure = { message in
            FileHandle.standardError.write(Data("Bird Tagger web view failed: \(message)\n".utf8))
        }

        let webView = controller.webView
        webView.frame = NSRect(x: 0, y: 0, width: 1320, height: 880)
        webView.autoresizingMask = [.width, .height]

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1320, height: 880),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "RevyBirdr Bird Tagger"
        window.minSize = NSSize(width: 960, height: 640)
        window.isReleasedWhenClosed = false
        window.contentView = webView
        window.center()
        self.window = window
        if !selftest {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }

        do {
            let server = try ServerProcess()
            self.server = server
            server.start { [weak self] result in
                switch result {
                case .success(let url):
                    self?.controller?.load(url: url)
                case .failure(let error):
                    if selftest {
                        FileHandle.standardError.write(Data("SELFTEST ERROR \(error.localizedDescription)\n".utf8))
                        NSApp.terminate(nil)
                    } else {
                        self?.showStartupError(error)
                    }
                }
            }
        } catch {
            if selftest {
                FileHandle.standardError.write(Data("SELFTEST ERROR \(error.localizedDescription)\n".utf8))
                NSApp.terminate(nil)
            } else {
                showStartupError(error)
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        server?.stop()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    private func showStartupError(_ error: Error) {
        let alert = NSAlert()
        alert.messageText = "Couldn’t start RevyBirdr Bird Tagger"
        alert.informativeText = error.localizedDescription
        alert.alertStyle = .critical
        alert.addButton(withTitle: "OK")
        alert.runModal()
        NSApp.terminate(nil)
    }

    private func runSelfTest() {
        guard !didStart else { return }
        didStart = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) { [weak self] in
            guard let webView = self?.controller?.webView else {
                NSApp.terminate(nil)
                return
            }
            let js = "JSON.stringify({ title: document.title, grid: !!document.getElementById('identifyGrid'), data: !!(window.fetch), library: (document.getElementById('libraryName') || {}).textContent || '' })"
            webView.evaluateJavaScript(js) { result, error in
                if let result = result {
                    print("SELFTEST \(result)")
                } else {
                    print("SELFTEST ERROR \(error?.localizedDescription ?? "unknown")")
                }
                fflush(stdout)
                self?.server?.stop()
                NSApp.terminate(nil)
            }
        }
    }

    private func buildMenu() {
        let mainMenu = NSMenu()

        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appItem.submenu = appMenu
        appMenu.addItem(withTitle: "About RevyBirdr Bird Tagger", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Bird Tagger", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Bird Tagger", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editItem.submenu = editMenu
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: Selector(("cut:")), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: Selector(("copy:")), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: Selector(("paste:")), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: Selector(("selectAll:")), keyEquivalent: "a")

        let viewItem = NSMenuItem()
        mainMenu.addItem(viewItem)
        let viewMenu = NSMenu(title: "View")
        viewItem.submenu = viewMenu
        let reloadItem = viewMenu.addItem(withTitle: "Reload", action: #selector(reloadPage(_:)), keyEquivalent: "r")
        reloadItem.target = self
        viewMenu.addItem(.separator())
        let fullScreen = viewMenu.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fullScreen.keyEquivalentModifierMask = [.command, .control]

        let windowItem = NSMenuItem()
        mainMenu.addItem(windowItem)
        let windowMenu = NSMenu(title: "Window")
        windowItem.submenu = windowMenu
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadPage(_ sender: Any?) {
        controller?.reload()
    }
}
