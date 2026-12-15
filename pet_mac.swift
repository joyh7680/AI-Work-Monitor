// The desktop pet's window on macOS.
//
// Tk 9 paints a transparent window black once it moves or redraws, so on macOS the
// pet runs in this small AppKit program and pet.py talks to it through pipes.
// Usage: pet-helper <chosen pet folder> <skins folder> [more folders to list pets from...]
// A pet folder holds either pet.json with PNG frames (this app's format) or, like a
// Deskling skin, one picture per pose: idle, walk, working, waiting, done (.png, .gif,
// animated APNG or GIF allowed) with an optional skin.json {"name": ..., "height": ...}.
// stdin, one JSON object per line:
//   {"mood": "idle|busy|alert"}
//   {"say": "text", "alert": false, "done": false}
//   {"config": {"size": 1.0, "bubbles": true, "visible": true, "still": false}}
//     still: stay in place (no wandering; while busy it works without walking away),
//     though the user can still drag it somewhere else.
//   {"tasks": {"summary": "...", "items": [{"key": "...", "title": "...", "state": "..."}]}}
// stdout, one word per line, for the dashboard: click, dashboard, settings, quit,
//   open <task key>, size <scale>, bubbles 0|1, visible 0|1, still 0|1, pet <folder>.
// "click" (on the pet) and "dashboard" (menu) both bring the dashboard window forward,
// even when its 숨기기 button has hidden it.
// The menu bar icon carries the same controls as the dashboard's settings.
import AppKit

let TICK = 0.04
let SIZES: [(String, CGFloat)] = [("작게", 0.75), ("보통", 1), ("크게", 1.25), ("아주 크게", 1.5)]

func emit(_ line: String) {
    print(line)
    fflush(stdout)
}

struct State {
    var right: [NSImage]
    var left: [NSImage]
    var ms: Int
    var speed: CGFloat
}

func readJSON(_ url: URL) -> [String: Any]? {
    guard let data = try? Data(contentsOf: url) else { return nil }
    return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
}

func mirrored(_ image: NSImage) -> NSImage {
    NSImage(size: image.size, flipped: false) { rect in
        let transform = NSAffineTransform()
        transform.translateX(by: rect.width, yBy: 0)
        transform.scaleX(by: -1, yBy: 1)
        transform.concat()
        image.draw(in: rect)
        return true
    }
}

/// Frames of a still or animated PNG/GIF, shown `height` points tall, with the average frame time.
func frames(_ url: URL, height: CGFloat) -> ([NSImage], Int)? {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
    var images: [NSImage] = [], total = 0.0
    for index in 0..<min(CGImageSourceGetCount(source), 240) {
        guard let image = CGImageSourceCreateImageAtIndex(source, index, nil), image.height > 0,
              image.width <= 4096, image.height <= 4096 else { continue }
        let size = NSSize(width: CGFloat(image.width) * height / CGFloat(image.height), height: height)
        images.append(NSImage(cgImage: image, size: size))
        let properties = CGImageSourceCopyPropertiesAtIndex(source, index, nil) as? [CFString: Any]
        let gif = properties?[kCGImagePropertyGIFDictionary] as? [CFString: Any]
        let png = properties?[kCGImagePropertyPNGDictionary] as? [CFString: Any]
        let delay = gif?[kCGImagePropertyGIFUnclampedDelayTime] as? Double ?? gif?[kCGImagePropertyGIFDelayTime] as? Double
            ?? png?[kCGImagePropertyAPNGUnclampedDelayTime] as? Double ?? png?[kCGImagePropertyAPNGDelayTime] as? Double ?? 0.1
        total += delay < 0.02 ? 0.1 : delay
    }
    return images.isEmpty ? nil : (images, max(20, Int(total * 1000) / images.count))
}

/// A skin in the Deskling layout: one picture per pose.
func loadSkin(_ folder: URL) -> [String: State] {
    let entries = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
    let height = CGFloat(min(max(readJSON(folder.appendingPathComponent("skin.json"))?["height"] as? Double ?? 96, 16), 512))
    func pose(_ names: [String]) -> ([NSImage], Int)? {
        for name in names {
            let match = entries.filter { $0.deletingPathExtension().lastPathComponent.lowercased() == name
                && ["png", "gif"].contains($0.pathExtension.lowercased()) }.sorted { $0.path < $1.path }
            for url in match { if let found = frames(url, height: height) { return found } }
        }
        return nil
    }
    var result: [String: State] = [:]
    // The dashboard's moods: walk while busy, alert while a task waits for the user.
    for (state, names) in [("idle", ["idle"]), ("walk", ["walk", "working"]), ("alert", ["waiting"]), ("done", ["done"])] {
        if let (images, ms) = pose(names) {
            result[state] = State(right: images, left: images.map(mirrored), ms: ms, speed: state == "walk" ? 1.4 : 0)
        }
    }
    return result
}

func petName(_ folder: URL) -> String {
    readJSON(folder.appendingPathComponent("pet.json"))?["name"] as? String
        ?? readJSON(folder.appendingPathComponent("skin.json"))?["name"] as? String
        ?? folder.lastPathComponent
}

/// Pet folders inside each listed folder that have at least an idle picture.
func listPets(_ roots: [URL]) -> [(name: String, folder: URL)] {
    var found: [(String, URL)] = []
    for root in roots {
        let children = (try? FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: [.isDirectoryKey])) ?? []
        for folder in children.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
            if names.contains("pet.json") || names.contains(where: { ["idle.png", "idle.gif"].contains($0.lowercased()) }) {
                found.append((petName(folder), folder))
            }
        }
    }
    return found
}

func loadStates(_ folder: URL) -> [String: State] {
    guard let spec = readJSON(folder.appendingPathComponent("pet.json")) else { return loadSkin(folder) }
    guard let states = spec["states"] as? [String: [String: Any]] else { return [:] }
    var result: [String: State] = [:]
    for (name, state) in states {
        let files = state["frames"] as? [String] ?? []
        let right = files.compactMap { NSImage(contentsOf: folder.appendingPathComponent($0)) }
        let left = files.compactMap { file -> NSImage? in
            let stem = (file as NSString).deletingPathExtension
            return NSImage(contentsOf: folder.appendingPathComponent(stem + "_left.png"))
        }
        if right.isEmpty { continue }
        result[name] = State(right: right, left: left.count == right.count ? left : right,
                             ms: max(1, state["ms"] as? Int ?? 120),
                             speed: CGFloat(state["speed"] as? Double ?? 0))
    }
    return result
}

final class PetView: NSView {
    var W: CGFloat = 260, H: CGFloat = 230, scale: CGFloat = 1
    var image: NSImage?
    var lift: CGFloat = 0
    var alert = false
    var bubble = ""
    var bubbleAlert = false
    var onPress: ((NSEvent) -> Void)?
    var onDrag: ((NSEvent) -> Void)?
    var onRelease: ((NSEvent) -> Void)?

    override var isFlipped: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { onPress?(event) }
    override func mouseDragged(with event: NSEvent) { onDrag?(event) }
    override func mouseUp(with event: NSEvent) { onRelease?(event) }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }

    override func draw(_ dirty: NSRect) {
        NSColor.clear.set()
        dirty.fill()
        guard let image = image else { return }
        let size = NSSize(width: image.size.width * scale, height: image.size.height * scale)
        let bottom = H - 4 - lift
        var top = bottom - size.height
        image.draw(in: NSRect(x: (W - size.width) / 2, y: top, width: size.width, height: size.height),
                   from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        let bold = NSFont.boldSystemFont(ofSize: 13)
        if alert {
            let badge = NSRect(x: W / 2 - 12, y: top - 26, width: 24, height: 24)
            let path = NSBezierPath(ovalIn: badge)
            NSColor(red: 0.91, green: 0.27, blue: 0.35, alpha: 1).setFill()
            path.fill()
            NSColor.white.setStroke()
            path.lineWidth = 2
            path.stroke()
            let mark = NSAttributedString(string: "!", attributes: [.font: bold, .foregroundColor: NSColor.white])
            let size = mark.size()
            mark.draw(at: NSPoint(x: W / 2 - size.width / 2, y: badge.midY - size.height / 2))
            top -= 28
        }
        if !bubble.isEmpty { drawBubble(bottom: top - 6, font: bold) }
    }

    func drawBubble(bottom: CGFloat, font: NSFont) {
        let style = NSMutableParagraphStyle()
        style.alignment = .center
        let ink = bubbleAlert ? NSColor(red: 0.48, green: 0.08, blue: 0.15, alpha: 1)
                              : NSColor(red: 0.08, green: 0.16, blue: 0.25, alpha: 1)
        let text = NSAttributedString(string: bubble, attributes: [.font: font, .foregroundColor: ink, .paragraphStyle: style])
        let box = text.boundingRect(with: NSSize(width: W - 28, height: 200), options: [.usesLineFragmentOrigin])
        let low = max(box.height + 10, bottom - 10)
        let frame = NSRect(x: W / 2 - box.width / 2 - 9, y: low - box.height - 8, width: box.width + 18, height: box.height + 14)
        let shape = NSBezierPath(roundedRect: frame, xRadius: 10, yRadius: 10)
        let tail = NSBezierPath()
        tail.move(to: NSPoint(x: W / 2 - 7, y: frame.maxY - 1))
        tail.line(to: NSPoint(x: W / 2, y: frame.maxY + 9))
        tail.line(to: NSPoint(x: W / 2 + 7, y: frame.maxY - 1))
        let edge = bubbleAlert ? NSColor(red: 0.91, green: 0.27, blue: 0.35, alpha: 1) : ink
        NSColor.white.setFill()
        edge.setStroke()
        shape.lineWidth = 2
        tail.lineWidth = 2
        shape.fill()
        shape.stroke()
        tail.fill()
        tail.stroke()
        NSColor.white.setFill()
        NSRect(x: W / 2 - 6, y: frame.maxY - 3, width: 12, height: 3).fill()
        text.draw(with: NSRect(x: W / 2 - box.width / 2, y: frame.minY + 7, width: box.width, height: box.height),
                  options: [.usesLineFragmentOrigin])
    }
}

final class Pet: NSObject, NSMenuDelegate {
    var states: [String: State]
    var folder: URL
    let roots: [URL], skins: URL
    var baseW: CGFloat = 170, baseH: CGFloat = 144
    let window: NSWindow
    let view = PetView()
    let status = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    var x: CGFloat, y: CGFloat, screenLeft: CGFloat, screenWidth: CGFloat
    var W: CGFloat = 260, H: CGFloat = 230
    var scale: CGFloat = 1, bubbles = true, visible = true, still = false
    var summary = "", tasks: [[String: String]] = []
    var actions: [() -> Void] = []
    var dir: CGFloat = -1, time = 0, mode = "idle", rest = 3000
    var bubbleUntil = 0, doneUntil = 0
    var press: (start: NSPoint, origin: NSPoint, moved: Bool)?
    var screenBottom: CGFloat = 0, screenTop: CGFloat = 900

    init(states: [String: State], folder: URL, skins: URL, roots: [URL]) {
        self.states = states
        self.folder = folder
        self.skins = skins
        self.roots = roots
        let screen = Pet.primary()
        screenLeft = screen.minX
        screenWidth = screen.width
        screenBottom = screen.minY
        screenTop = screen.maxY
        x = screen.maxX - 260 - 120
        y = screen.minY
        window = NSWindow(contentRect: NSRect(x: x, y: y, width: W, height: H),
                          styleMask: .borderless, backing: .buffered, defer: false)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.level = .floating
        window.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
        view.frame = NSRect(x: 0, y: 0, width: W, height: H)
        window.contentView = view
        super.init()
        status.button?.image = NSImage(systemSymbolName: "checklist", accessibilityDescription: "AI Work Monitor")
        status.button?.toolTip = "AI Work Monitor"
        let menu = NSMenu()
        menu.delegate = self
        status.menu = menu
        measure()
        resize()
        view.onPress = { [unowned self] event in
            self.press = (NSEvent.mouseLocation, NSPoint(x: self.x, y: self.y), false)
        }
        // Drag anywhere on the screen; the pet keeps walking at the height where it is dropped.
        view.onDrag = { [unowned self] _ in
            guard let press = self.press else { return }
            let now = NSEvent.mouseLocation
            let dx = now.x - press.start.x, dy = now.y - press.start.y
            if abs(dx) > 4 || abs(dy) > 4 || press.moved {
                self.press = (press.start, press.origin, true)
                // Walk on whichever display the pointer is on.
                if let screen = NSScreen.screens.first(where: { NSMouseInRect(now, $0.frame, false) }) {
                    self.use(screen.visibleFrame)
                }
                self.x = min(max(self.screenLeft, press.origin.x + dx), self.screenLeft + self.screenWidth - self.W)
                self.y = min(max(self.screenBottom, press.origin.y + dy), self.screenTop - self.H)
                self.window.setFrameOrigin(NSPoint(x: self.x, y: self.y))
            }
        }
        view.onRelease = { [unowned self] _ in
            let moved = self.press?.moved ?? false
            self.press = nil
            if !moved {
                self.bubbleUntil = 0
                emit("click")
            }
        }
        window.orderFrontRegardless()
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification,
                                               object: nil, queue: .main) { [unowned self] _ in self.screensChanged() }
        Timer.scheduledTimer(withTimeInterval: TICK, repeats: true) { [unowned self] _ in self.step() }
    }

    func current() -> String {
        if time < doneUntil && states["done"] != nil { return "done" }
        if mode == "alert" { return states["alert"] != nil ? "alert" : "idle" }
        if press != nil { return "idle" }
        if mode == "busy" || (!still && rest <= 0) { return "walk" }
        return states["sleep"] != nil && rest > 1500 ? "sleep" : "idle"
    }

    func step() {
        time += Int(TICK * 1000)
        let state = current()
        if state == "walk" && !still {
            let speed = (states["walk"]?.speed ?? 0) > 0 ? states["walk"]!.speed : 1.6
            x += dir * speed * (mode == "busy" ? 1.5 : 1)
            let right = screenLeft + screenWidth - W
            if x <= screenLeft || x >= right || Double.random(in: 0..<1) < 0.003 {
                dir *= -1
                x = min(max(screenLeft, x), right)
            }
            if mode != "busy" && rest <= 0 {
                rest -= Int(TICK * 1000)
                if rest < -Int.random(in: 6000...16000) { rest = Int.random(in: 6000...20000) }
            }
        } else if mode == "idle" {
            rest -= Int(TICK * 1000)
            // Staying in place: rest again instead of setting off on a walk.
            if still && rest <= 0 { rest = Int.random(in: 6000...20000) }
        }
        window.setFrameOrigin(NSPoint(x: x.rounded(), y: y))
        guard let info = states[state] ?? states["idle"] else { return }
        let frames = dir < 0 ? info.left : info.right
        let image = frames[(time / info.ms) % frames.count]
        let lift: CGFloat = state == "alert" && states["alert"] == nil ? CGFloat(abs(((time / 60) % 8) - 4) * 2) : 0
        let bubble = time >= bubbleUntil || !bubbles ? "" : view.bubble
        // Redraw only when the picture changes; moving the window needs no redraw.
        if image !== view.image || lift != view.lift || view.alert != (mode == "alert") || bubble != view.bubble {
            view.image = image
            view.lift = lift
            view.alert = mode == "alert"
            view.bubble = bubble
            view.needsDisplay = true
        }
    }

    static func primary() -> NSRect {
        (NSScreen.screens.first ?? NSScreen.main)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
    }

    func use(_ screen: NSRect) {
        screenLeft = screen.minX
        screenWidth = screen.width
        screenBottom = screen.minY
        screenTop = screen.maxY
    }

    /// A display was unplugged or rearranged: come back to the main display if the pet was left outside.
    func screensChanged() {
        let center = NSPoint(x: x + W / 2, y: y + 20)
        if let screen = NSScreen.screens.first(where: { NSMouseInRect(center, $0.frame, false) }) {
            use(screen.visibleFrame)
        } else {
            use(Pet.primary())
            x = screenLeft + screenWidth - W - 120
            y = screenBottom
        }
        x = min(max(screenLeft, x), screenLeft + screenWidth - W)
        y = min(max(screenBottom, y), screenTop - H)
        window.setFrameOrigin(NSPoint(x: x, y: y))
    }

    func measure() {
        let all = states.values.flatMap { $0.right }
        baseW = all.map { $0.size.width }.max() ?? 170
        baseH = all.map { $0.size.height }.max() ?? 144
    }

    func choose(pet folder: URL) {
        let loaded = loadStates(folder)
        guard loaded["idle"] != nil else { return }
        states = loaded
        self.folder = folder
        view.image = nil
        measure()
        resize()
        emit("pet " + folder.path)
    }

    func resize() {
        W = max(260, (baseW * scale).rounded() + 30)
        H = (baseH * scale).rounded() + 90
        view.W = W
        view.H = H
        view.scale = scale
        x = min(x, screenLeft + screenWidth - W)
        window.setFrame(NSRect(x: x, y: y, width: W, height: H), display: true)
        view.frame = NSRect(x: 0, y: 0, width: W, height: H)
        view.needsDisplay = true
    }

    func show(_ on: Bool) {
        visible = on
        if on { window.orderFrontRegardless() } else { window.orderOut(nil) }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        actions.removeAll()
        label(menu, summary.isEmpty ? "진행 중인 작업이 없습니다" : summary)
        for task in tasks.prefix(8) {
            let key = task["key"] ?? ""
            let line = "\(task["state"] ?? "")  ·  \(task["title"] ?? "")"
            add(menu, String(line.prefix(60))) { emit("open " + key) }
        }
        menu.addItem(.separator())
        add(menu, "대시보드 열기") { emit("dashboard") }
        menu.addItem(.separator())
        let sizes = NSMenu()
        for (name, value) in SIZES {
            add(sizes, name, checked: abs(value - scale) < 0.01) { [unowned self] in
                self.scale = value
                self.resize()
                emit("size \(value)")
            }
        }
        let pets = NSMenu()
        for entry in listPets(roots) {
            add(pets, entry.name, checked: entry.folder.standardizedFileURL == folder.standardizedFileURL) { [unowned self] in
                self.choose(pet: entry.folder)
            }
        }
        pets.addItem(.separator())
        add(pets, "스킨 폴더 열기") { [unowned self] in
            try? FileManager.default.createDirectory(at: self.skins, withIntermediateDirectories: true)
            NSWorkspace.shared.open(self.skins)
        }
        let petItem = NSMenuItem(title: "펫 고르기", action: nil, keyEquivalent: "")
        petItem.submenu = pets
        menu.addItem(petItem)
        let sizeItem = NSMenuItem(title: "펫 크기", action: nil, keyEquivalent: "")
        sizeItem.submenu = sizes
        menu.addItem(sizeItem)
        add(menu, "말풍선 보이기", checked: bubbles) { [unowned self] in
            self.bubbles.toggle()
            emit("bubbles \(self.bubbles ? 1 : 0)")
        }
        add(menu, "제자리에 있기", checked: still) { [unowned self] in
            self.still.toggle()
            emit("still \(self.still ? 1 : 0)")
        }
        add(menu, visible ? "펫 숨기기" : "펫 보이기") { [unowned self] in
            self.show(!self.visible)
            emit("visible \(self.visible ? 1 : 0)")
        }
        add(menu, "설정…") { emit("settings") }
        menu.addItem(.separator())
        add(menu, "AI Work Monitor 종료") { emit("quit") }
    }

    func label(_ menu: NSMenu, _ title: String) {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        item.isEnabled = false
        menu.addItem(item)
    }

    func add(_ menu: NSMenu, _ title: String, checked: Bool = false, _ run: @escaping () -> Void) {
        let item = NSMenuItem(title: title, action: #selector(choose(_:)), keyEquivalent: "")
        item.target = self
        item.tag = actions.count
        item.state = checked ? .on : .off
        actions.append(run)
        menu.addItem(item)
    }

    @objc func choose(_ item: NSMenuItem) {
        if item.tag < actions.count { actions[item.tag]() }
    }

    func handle(_ line: String) {
        guard let data = line.data(using: .utf8),
              let message = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        if let mood = message["mood"] as? String { mode = mood }
        if let config = message["config"] as? [String: Any] {
            if let size = config["size"] as? Double, SIZES.contains(where: { abs($0.1 - CGFloat(size)) < 0.01 }) {
                scale = CGFloat(size)
                resize()
            }
            if let on = config["bubbles"] as? Bool { bubbles = on }
            if let on = config["still"] as? Bool { still = on }
            if let on = config["visible"] as? Bool { show(on) }
        }
        if let list = message["tasks"] as? [String: Any] {
            summary = list["summary"] as? String ?? ""
            tasks = (list["items"] as? [[String: String]]) ?? []
            status.button?.toolTip = summary.isEmpty ? "AI Work Monitor" : "AI Work Monitor · " + summary
        }
        if let text = message["say"] as? String {
            view.bubble = text
            view.needsDisplay = true
            view.bubbleAlert = message["alert"] as? Bool ?? false
            bubbleUntil = time + 7000
            if message["done"] as? Bool ?? false { doneUntil = time + 2500 }
        }
    }
}

let arguments = CommandLine.arguments.dropFirst().map { URL(fileURLWithPath: $0) }
guard arguments.count >= 2 else {
    FileHandle.standardError.write("usage: pet-helper <pet folder> <skins folder> [folders...]\n".data(using: .utf8)!)
    exit(2)
}
let chosen = arguments[0], skins = arguments[1]
// The menu lists the extra folders (built-in pets first), then the user's skins.
let roots = Array(arguments.dropFirst(2)) + [skins]
let states = loadStates(chosen)
guard states["idle"] != nil else {
    FileHandle.standardError.write("the pet folder has no idle frames\n".data(using: .utf8)!)
    exit(1)
}
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let pet = Pet(states: states, folder: chosen, skins: skins, roots: Array(NSOrderedSet(array: roots).array as! [URL]))
// Read commands off the main thread; quit when the app closes our stdin.
Thread.detachNewThread {
    while let line = readLine() {
        DispatchQueue.main.async { pet.handle(line) }
    }
    DispatchQueue.main.async { exit(0) }
}
app.run()
