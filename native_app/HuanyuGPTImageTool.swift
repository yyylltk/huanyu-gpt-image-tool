import AppKit
import Foundation

let appName = "寰宇GPT做图工具"
let modelName = "gpt-image-2"
let defaultOutputDir = NSHomeDirectory() + "/Desktop/寰宇GPT做图输出"
let imageExts: Set<String> = ["png","jpg","jpeg","webp","gif","bmp","tif","tiff"]

struct AppConfig: Codable {
    var baseURL: String = ""
    var apiKey: String = ""
    var outputDir: String = defaultOutputDir
    var pollInterval: Int = 6
    var pollTimeout: Int = 1800
}

final class BatchTask: Codable {
    var rowNo: Int
    var prompt: String
    var referenceNames: [String]
    var refPaths: [String]
    var aspect: String
    var repeatCount: Int
    var status: String
    var error: String
    var outputs: [String]
    var taskIds: [String]
    var nameStem: String
    enum CodingKeys: String, CodingKey { case rowNo, prompt, referenceNames, refPaths, aspect, status, error, outputs, taskIds, nameStem; case repeatCount = "repeat" }
}

func configURL() -> URL {
    let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/\(appName)")
    try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return dir.appendingPathComponent("config.json")
}

func normalizeBaseURL(_ s: String) -> String {
    var u = s.trimmingCharacters(in: .whitespacesAndNewlines)
    if u.isEmpty { return "" }
    if !u.lowercased().hasPrefix("http://") && !u.lowercased().hasPrefix("https://") { u = "https://" + u }
    while u.hasSuffix("/") { u.removeLast() }
    return u
}

func sanitizeFileName(_ s: String, fallback: String = "image") -> String {
    var result = s.trimmingCharacters(in: .whitespacesAndNewlines)
    let illegal = CharacterSet(charactersIn: "\\/:*?\"<>|").union(.controlCharacters)
    result = result.components(separatedBy: illegal).joined(separator: "_")
    result = result.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
        .trimmingCharacters(in: CharacterSet(charactersIn: " ."))
    if result.isEmpty { result = fallback }
    if result.count > 160 { result = String(result.prefix(160)) }
    return result
}

func ensureDir(_ path: String) -> URL {
    let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
    try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

func uniquePath(dir: URL, stem: String, ext: String) -> URL {
    let safeStem = sanitizeFileName(stem)
    let e = ext.hasPrefix(".") ? ext : ".\(ext)"
    var url = dir.appendingPathComponent(safeStem + e)
    if !FileManager.default.fileExists(atPath: url.path) { return url }
    var i = 2
    while true {
        url = dir.appendingPathComponent("\(safeStem)_\(i)\(e)")
        if !FileManager.default.fileExists(atPath: url.path) { return url }
        i += 1
    }
}

func mimeType(for path: String) -> String {
    let ext = URL(fileURLWithPath: path).pathExtension.lowercased()
    switch ext {
    case "jpg", "jpeg": return "image/jpeg"
    case "webp": return "image/webp"
    case "gif": return "image/gif"
    case "bmp": return "image/bmp"
    case "tif", "tiff": return "image/tiff"
    default: return "image/png"
    }
}

func extFromMime(_ mime: String) -> String? {
    switch mime.lowercased() {
    case "image/png": return ".png"
    case "image/jpeg", "image/jpg": return ".jpg"
    case "image/webp": return ".webp"
    case "image/gif": return ".gif"
    case "image/bmp": return ".bmp"
    case "image/tiff": return ".tiff"
    default: return nil
    }
}

func dataURL(fromFile path: String) throws -> String {
    let data = try Data(contentsOf: URL(fileURLWithPath: path))
    let mb = Double(data.count) / 1024.0 / 1024.0
    if mb > 15.0 { throw NSError(domain: appName, code: 1, userInfo: [NSLocalizedDescriptionKey: "参考图过大：\(URL(fileURLWithPath: path).lastPathComponent)（\(String(format: "%.2f", mb)) MB），最大 15 MB"]) }
    return "data:\(mimeType(for: path));base64," + data.base64EncodedString()
}

func jsonString(_ obj: Any) -> String {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted]), let s = String(data: data, encoding: .utf8) { return s }
    return ""
}

func isNull(_ x: Any) -> Bool { return x is NSNull }

func findFirst(_ obj: Any, keys: Set<String>) -> Any? {
    if let dict = obj as? [String: Any] {
        for (k,v) in dict where keys.contains(k.lowercased()) && !isNull(v) {
            if let s = v as? String, s.isEmpty { continue }
            return v
        }
        for (_,v) in dict { if let found = findFirst(v, keys: keys) { return found } }
    } else if let arr = obj as? [Any] {
        for v in arr { if let found = findFirst(v, keys: keys) { return found } }
    }
    return nil
}

func extractTaskID(_ obj: Any) -> String? {
    if let v = findFirst(obj, keys: ["id","task_id","taskid","videoid","video_id"]) { return String(describing: v) }
    return nil
}

func extractStatus(_ obj: Any) -> String {
    if let v = findFirst(obj, keys: ["status","state"]) { return String(describing: v).lowercased() }
    return ""
}

func doneStatus(_ s: String) -> Bool { ["completed","succeeded","success","done","finished"].contains(s) }
func failStatus(_ s: String) -> Bool { ["failed","failure","error","cancelled","canceled","expired"].contains(s) }

func collectURLs(_ obj: Any) -> [String] {
    var res: [String] = []
    let urlKeys: Set<String> = ["url","image_url","imageurl","video_url","videourl","download_url","downloadurl"]
    let b64Keys: Set<String> = ["b64_json","base64","image_base64"]
    func walk(_ x: Any) {
        if let dict = x as? [String: Any] {
            for (k,v) in dict where !isNull(v) {
                let lk = k.lowercased()
                if urlKeys.contains(lk), let s = v as? String, !s.isEmpty { res.append(s) }
                else if b64Keys.contains(lk), let s = v as? String, !s.isEmpty { res.append(s.hasPrefix("data:image/") ? s : "data:image/png;base64," + s) }
                else if lk == "links", let links = v as? [String: Any] { for (_,vv) in links { if let s = vv as? String, !s.isEmpty { res.append(s) } } }
                else { walk(v) }
            }
        } else if let arr = x as? [Any] { for v in arr { walk(v) } }
    }
    walk(obj)
    var seen = Set<String>(); var out: [String] = []
    for u in res where !seen.contains(u) { seen.insert(u); out.append(u) }
    return out
}

final class TrustAllDelegate: NSObject, URLSessionDelegate {
    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge, completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        if let trust = challenge.protectionSpace.serverTrust { completionHandler(.useCredential, URLCredential(trust: trust)) }
        else { completionHandler(.performDefaultHandling, nil) }
    }
}

final class APIClient {
    let baseURL: String
    let apiKey: String
    let session: URLSession
    init(config: AppConfig) throws {
        self.baseURL = normalizeBaseURL(config.baseURL)
        self.apiKey = config.apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        if baseURL.isEmpty { throw NSError(domain: appName, code: 2, userInfo: [NSLocalizedDescriptionKey: "请先填写供应商地址"]) }
        if apiKey.isEmpty { throw NSError(domain: appName, code: 3, userInfo: [NSLocalizedDescriptionKey: "请先填写 API Key"]) }
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 60
        self.session = URLSession(configuration: cfg, delegate: TrustAllDelegate(), delegateQueue: nil)
    }
    func requestJSON(method: String, path: String, body: Any? = nil, timeout: TimeInterval = 30) throws -> Any {
        guard let url = URL(string: baseURL + (path.hasPrefix("/") ? path : "/" + path)) else { throw NSError(domain: appName, code: 4, userInfo: [NSLocalizedDescriptionKey: "URL 无效"]) }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = method
        req.setValue("Bearer \(apiKey)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue(appName, forHTTPHeaderField: "User-Agent")
        if let body = body {
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let sem = DispatchSemaphore(value: 0)
        var resultData: Data?; var resultResp: URLResponse?; var resultErr: Error?
        session.dataTask(with: req) { data, resp, err in resultData = data; resultResp = resp; resultErr = err; sem.signal() }.resume()
        sem.wait()
        if let err = resultErr { throw err }
        let status = (resultResp as? HTTPURLResponse)?.statusCode ?? 0
        let data = resultData ?? Data()
        let obj = data.isEmpty ? [:] : ((try? JSONSerialization.jsonObject(with: data)) ?? (String(data: data, encoding: .utf8) ?? ""))
        if status < 200 || status >= 300 {
            var msg = "HTTP \(status)"
            if let dict = obj as? [String: Any] { msg += ": " + (dict["message"] as? String ?? dict["error"] as? String ?? jsonString(dict)) }
            else if let s = obj as? String { msg += ": " + s.prefix(500) }
            throw NSError(domain: appName, code: status, userInfo: [NSLocalizedDescriptionKey: msg])
        }
        return obj
    }
    func submit(prompt: String, aspect: String, refs: [String]) throws -> Any {
        let urls = try refs.map { try dataURL(fromFile: $0) }
        let payload: [String: Any] = ["model": modelName, "prompt": prompt, "metadata": ["aspectRatio": aspect.isEmpty ? "auto" : aspect, "urls": urls]]
        return try requestJSON(method: "POST", path: "/v1/videos", body: payload, timeout: 60)
    }
    func query(taskID: String) throws -> Any { try requestJSON(method: "GET", path: "/v1/videos/\(taskID.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? taskID)", timeout: 30) }
    func download(urlString: String, outDir: URL, stem: String) throws -> URL {
        if urlString.hasPrefix("data:image/") {
            guard let comma = urlString.firstIndex(of: ",") else { throw NSError(domain: appName, code: 5, userInfo: [NSLocalizedDescriptionKey: "data URL 无效"]) }
            let header = String(urlString[..<comma])
            let b64 = String(urlString[urlString.index(after: comma)...])
            let mime = header.replacingOccurrences(of: "data:", with: "").components(separatedBy: ";").first ?? "image/png"
            let ext = extFromMime(mime) ?? ".png"
            guard let data = Data(base64Encoded: b64) else { throw NSError(domain: appName, code: 6, userInfo: [NSLocalizedDescriptionKey: "图片 Base64 解码失败"]) }
            let p = uniquePath(dir: outDir, stem: stem, ext: ext); try data.write(to: p); return p
        }
        guard let url = URL(string: urlString) else { throw NSError(domain: appName, code: 7, userInfo: [NSLocalizedDescriptionKey: "图片链接无效"]) }
        let sem = DispatchSemaphore(value: 0)
        var resultData: Data?; var resultResp: URLResponse?; var resultErr: Error?
        session.dataTask(with: url) { data, resp, err in resultData = data; resultResp = resp; resultErr = err; sem.signal() }.resume()
        sem.wait()
        if let err = resultErr { throw err }
        let mime = (resultResp as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Type")?.components(separatedBy: ";").first ?? ""
        var ext = extFromMime(mime) ?? url.pathExtension
        if ext.isEmpty { ext = ".png" }
        if !ext.hasPrefix(".") { ext = "." + ext }
        if !imageExts.contains(String(ext.dropFirst()).lowercased()) { ext = ".png" }
        let p = uniquePath(dir: outDir, stem: stem, ext: ext)
        try (resultData ?? Data()).write(to: p)
        return p
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSTableViewDataSource, NSTableViewDelegate {
    var window: NSWindow!
    var config = AppConfig()
    var tasks: [BatchTask] = []
    var isRunning = false
    var stopRequested = false

    let baseURLField = NSTextField()
    let apiKeyField = NSSecureTextField()
    let defaultOutputField = NSTextField()
    let pollIntervalField = NSTextField()
    let pollTimeoutField = NSTextField()

    let excelField = NSTextField()
    let imageDirField = NSTextField()
    let batchOutputField = NSTextField()
    let summaryLabel = NSTextField(labelWithString: "未导入任务")
    let progress = NSProgressIndicator()
    let tableView = NSTableView()

    let manualPrompt = NSTextView()
    let manualRefs = NSTextView()
    let manualAspect = NSPopUpButton()
    let manualOutputField = NSTextField()
    let manualStatus = NSTextField(labelWithString: "等待提交")

    let logView = NSTextView()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        makeMenu()
        loadConfig()
        buildWindow()
        NSApp.activate(ignoringOtherApps: true)
        appendLog("✅ 原生桌面版已启动，不使用本地网页")
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func makeMenu() {
        let main = NSMenu(); let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu(); appMenu.addItem(NSMenuItem(title: "退出 \(appName)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")); appItem.submenu = appMenu
        NSApp.mainMenu = main
    }

    func loadConfig() {
        let url = configURL()
        if let data = try? Data(contentsOf: url), let c = try? JSONDecoder().decode(AppConfig.self, from: data) { config = c }
        config.baseURL = normalizeBaseURL(config.baseURL)
        if config.outputDir.isEmpty { config.outputDir = defaultOutputDir }
    }

    func saveConfig() {
        config.baseURL = normalizeBaseURL(baseURLField.stringValue)
        config.apiKey = apiKeyField.stringValue
        config.outputDir = defaultOutputField.stringValue.isEmpty ? defaultOutputDir : defaultOutputField.stringValue
        config.pollInterval = Int(pollIntervalField.stringValue) ?? 6
        config.pollTimeout = Int(pollTimeoutField.stringValue) ?? 1800
        if let data = try? JSONEncoder().encode(config) { try? data.write(to: configURL()) }
        baseURLField.stringValue = config.baseURL
    }

    func buildWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1160, height: 790), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = appName
        window.isReleasedWhenClosed = false
        window.center()
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 1160, height: 790))
        let root = NSStackView(); root.orientation = .vertical; root.spacing = 10; root.edgeInsets = NSEdgeInsets(top: 14, left: 14, bottom: 14, right: 14); root.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(root)
        NSLayoutConstraint.activate([
            root.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            root.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            root.topAnchor.constraint(equalTo: content.topAnchor),
            root.bottomAnchor.constraint(equalTo: content.bottomAnchor)
        ])
        window.contentView = content
        let title = NSTextField(labelWithString: "寰宇 GPT Image 2 做图工具")
        title.font = .boldSystemFont(ofSize: 24)
        root.addArrangedSubview(title)
        let tabs = NSTabView(); tabs.translatesAutoresizingMaskIntoConstraints = false
        let settingsItem = NSTabViewItem(identifier: "settings")
        settingsItem.label = "① 设置"
        settingsItem.view = settingsView()
        tabs.addTabViewItem(settingsItem)
        let batchItem = NSTabViewItem(identifier: "batch")
        batchItem.label = "② 批量做图"
        batchItem.view = batchView()
        tabs.addTabViewItem(batchItem)
        let manualItem = NSTabViewItem(identifier: "manual")
        manualItem.label = "③ 手动提交"
        manualItem.view = manualView()
        tabs.addTabViewItem(manualItem)
        root.addArrangedSubview(tabs)
        tabs.heightAnchor.constraint(greaterThanOrEqualToConstant: 500).isActive = true
        let logBox = NSBox(); logBox.title = "运行日志"; logBox.translatesAutoresizingMaskIntoConstraints = false
        let logScroll = NSScrollView(); logScroll.hasVerticalScroller = true; logScroll.translatesAutoresizingMaskIntoConstraints = false
        logView.isEditable = false; logView.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
        logScroll.documentView = logView; logBox.contentView = logScroll
        root.addArrangedSubview(logBox)
        logBox.heightAnchor.constraint(equalToConstant: 170).isActive = true
        fillConfigFields()
        window.makeKeyAndOrderFront(nil)
        window.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
            self.window.makeKeyAndOrderFront(nil)
            self.window.orderFrontRegardless()
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    func fillConfigFields() {
        baseURLField.stringValue = config.baseURL
        apiKeyField.stringValue = config.apiKey
        defaultOutputField.stringValue = config.outputDir
        batchOutputField.stringValue = config.outputDir
        manualOutputField.stringValue = config.outputDir
        pollIntervalField.stringValue = String(config.pollInterval)
        pollTimeoutField.stringValue = String(config.pollTimeout)
    }

    func formRow(_ label: String, _ view: NSView, buttonTitle: String? = nil, action: Selector? = nil) -> NSStackView {
        let row = NSStackView(); row.orientation = .horizontal; row.spacing = 8
        let lab = NSTextField(labelWithString: label); lab.widthAnchor.constraint(equalToConstant: 110).isActive = true
        row.addArrangedSubview(lab); row.addArrangedSubview(view)
        if let title = buttonTitle, let action = action { let b = NSButton(title: title, target: self, action: action); row.addArrangedSubview(b) }
        return row
    }

    func settingsView() -> NSView {
        let v = NSStackView(); v.orientation = .vertical; v.spacing = 12; v.edgeInsets = NSEdgeInsets(top: 14, left: 14, bottom: 14, right: 14)
        v.addArrangedSubview(formRow("供应商地址", baseURLField))
        v.addArrangedSubview(hint("例如：https://xxx.example.com（程序会调用 /v1/videos）"))
        v.addArrangedSubview(formRow("API Key", apiKeyField))
        v.addArrangedSubview(formRow("默认输出目录", defaultOutputField, buttonTitle: "选择", action: #selector(chooseDefaultOutput)))
        let intervalRow = NSStackView(); intervalRow.orientation = .horizontal; intervalRow.spacing = 10
        pollIntervalField.widthAnchor.constraint(equalToConstant: 80).isActive = true; pollTimeoutField.widthAnchor.constraint(equalToConstant: 100).isActive = true
        intervalRow.addArrangedSubview(NSTextField(labelWithString: "轮询间隔(秒)")); intervalRow.addArrangedSubview(pollIntervalField); intervalRow.addArrangedSubview(NSTextField(labelWithString: "单任务最长等待(秒)")); intervalRow.addArrangedSubview(pollTimeoutField)
        v.addArrangedSubview(intervalRow)
        v.addArrangedSubview(hint("固定模型：\(modelName)"))
        let buttons = NSStackView(); buttons.orientation = .horizontal; buttons.spacing = 10
        buttons.addArrangedSubview(NSButton(title: "保存设置", target: self, action: #selector(saveSettingsAction)))
        buttons.addArrangedSubview(NSButton(title: "测试连接", target: self, action: #selector(testConnectionAction)))
        v.addArrangedSubview(buttons)
        return v
    }

    func batchView() -> NSView {
        let v = NSStackView(); v.orientation = .vertical; v.spacing = 10; v.edgeInsets = NSEdgeInsets(top: 14, left: 14, bottom: 14, right: 14)
        v.addArrangedSubview(formRow("Excel 模板", excelField, buttonTitle: "选择", action: #selector(chooseExcel)))
        v.addArrangedSubview(formRow("参考图目录", imageDirField, buttonTitle: "选择", action: #selector(chooseImageDir)))
        v.addArrangedSubview(formRow("输出目录", batchOutputField, buttonTitle: "选择", action: #selector(chooseBatchOutput)))
        let buttons = NSStackView(); buttons.orientation = .horizontal; buttons.spacing = 10
        buttons.addArrangedSubview(NSButton(title: "导入/刷新任务", target: self, action: #selector(importBatchAction)))
        buttons.addArrangedSubview(NSButton(title: "提交批量任务", target: self, action: #selector(startBatchAction)))
        buttons.addArrangedSubview(NSButton(title: "停止", target: self, action: #selector(stopAction)))
        buttons.addArrangedSubview(NSButton(title: "打开输出目录", target: self, action: #selector(openBatchOutput)))
        v.addArrangedSubview(buttons)
        progress.minValue = 0; progress.maxValue = 100; progress.doubleValue = 0; progress.isIndeterminate = false
        v.addArrangedSubview(progress)
        v.addArrangedSubview(summaryLabel)
        v.addArrangedSubview(hint("命名规则：按 Excel「参考图」列第一张参考图文件名命名，重复自动追加 _2、_3。"))
        setupTable()
        let scroll = NSScrollView(); scroll.hasVerticalScroller = true; scroll.hasHorizontalScroller = true; scroll.documentView = tableView
        v.addArrangedSubview(scroll); scroll.heightAnchor.constraint(equalToConstant: 320).isActive = true
        return v
    }

    func manualView() -> NSView {
        let v = NSStackView(); v.orientation = .vertical; v.spacing = 10; v.edgeInsets = NSEdgeInsets(top: 14, left: 14, bottom: 14, right: 14)
        v.addArrangedSubview(NSTextField(labelWithString: "提示词"))
        let promptScroll = NSScrollView(); promptScroll.hasVerticalScroller = true; promptScroll.documentView = manualPrompt; promptScroll.heightAnchor.constraint(equalToConstant: 120).isActive = true; v.addArrangedSubview(promptScroll)
        manualAspect.addItems(withTitles: ["auto","1:1","9:16","16:9","3:4","4:3","2:3","3:2"])
        v.addArrangedSubview(formRow("宽高比", manualAspect))
        v.addArrangedSubview(formRow("输出目录", manualOutputField, buttonTitle: "选择", action: #selector(chooseManualOutput)))
        v.addArrangedSubview(NSTextField(labelWithString: "参考图路径（可多张，每行一个；不填就是文生图）"))
        let refScroll = NSScrollView(); refScroll.hasVerticalScroller = true; refScroll.documentView = manualRefs; refScroll.heightAnchor.constraint(equalToConstant: 95).isActive = true; v.addArrangedSubview(refScroll)
        let buttons = NSStackView(); buttons.orientation = .horizontal; buttons.spacing = 10
        buttons.addArrangedSubview(NSButton(title: "选择参考图", target: self, action: #selector(chooseManualRefs)))
        buttons.addArrangedSubview(NSButton(title: "提交并下载", target: self, action: #selector(startManualAction)))
        buttons.addArrangedSubview(NSButton(title: "停止", target: self, action: #selector(stopAction)))
        buttons.addArrangedSubview(NSButton(title: "打开输出目录", target: self, action: #selector(openManualOutput)))
        v.addArrangedSubview(buttons); v.addArrangedSubview(manualStatus)
        return v
    }

    func hint(_ text: String) -> NSTextField { let h = NSTextField(labelWithString: text); h.textColor = .secondaryLabelColor; h.font = .systemFont(ofSize: 12); return h }

    func setupTable() {
        tableView.dataSource = self; tableView.delegate = self
        let cols: [(String,String,CGFloat)] = [("row","行",50),("prompt","提示词",260),("refs","参考图",190),("aspect","比例",70),("repeat","次数",55),("status","状态",90),("output","输出/错误",320)]
        for c in cols { let col = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(c.0)); col.title = c.1; col.width = c.2; tableView.addTableColumn(col) }
    }

    func numberOfRows(in tableView: NSTableView) -> Int { tasks.count }
    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        let id = tableColumn?.identifier.rawValue ?? ""
        let t = tasks[row]
        let value: String
        switch id {
        case "row": value = String(t.rowNo)
        case "prompt": value = t.prompt
        case "refs": value = t.referenceNames.joined(separator: ", ")
        case "aspect": value = t.aspect
        case "repeat": value = String(t.repeatCount)
        case "status": value = t.status
        default: value = t.outputs.map { URL(fileURLWithPath: $0).lastPathComponent }.joined(separator: "; ").isEmpty ? t.error : t.outputs.map { URL(fileURLWithPath: $0).lastPathComponent }.joined(separator: "; ")
        }
        let cell = NSTableCellView(); let text = NSTextField(labelWithString: value); text.lineBreakMode = .byTruncatingTail; text.translatesAutoresizingMaskIntoConstraints = false
        if id == "status" { if t.status == "已完成" { text.textColor = .systemGreen } else if t.status == "失败" || t.status == "异常" { text.textColor = .systemRed } }
        cell.addSubview(text); NSLayoutConstraint.activate([text.leadingAnchor.constraint(equalTo: cell.leadingAnchor, constant: 4), text.trailingAnchor.constraint(equalTo: cell.trailingAnchor, constant: -4), text.centerYAnchor.constraint(equalTo: cell.centerYAnchor)])
        return cell
    }

    func appendLog(_ s: String) { DispatchQueue.main.async { let line = "[\(DateFormatter.localizedString(from: Date(), dateStyle: .none, timeStyle: .medium))] \(s)\n"; self.logView.string += line; self.logView.scrollToEndOfDocument(nil) } }
    func alert(_ msg: String) { DispatchQueue.main.async { let a = NSAlert(); a.messageText = msg; a.runModal() } }

    @objc func saveSettingsAction() { saveConfig(); appendLog("✅ 设置已保存"); alert("设置已保存") }
    @objc func testConnectionAction() { saveConfig(); DispatchQueue.global().async { do { let c = try APIClient(config: self.config); _ = try? c.requestJSON(method: "GET", path: "/api/status", timeout: 15); self.appendLog("✅ 连接测试完成（如 /api/status 不存在，不影响提交小任务验证）"); self.alert("连接测试完成") } catch { self.alert("测试失败：\(error.localizedDescription)") } } }
    @objc func chooseDefaultOutput() { chooseDir { self.defaultOutputField.stringValue = $0 } }
    @objc func chooseExcel() { chooseFile(types: ["xlsx","csv"]) { self.excelField.stringValue = $0; if self.imageDirField.stringValue.isEmpty { self.imageDirField.stringValue = URL(fileURLWithPath: $0).deletingLastPathComponent().path } } }
    @objc func chooseImageDir() { chooseDir { self.imageDirField.stringValue = $0 } }
    @objc func chooseBatchOutput() { chooseDir { self.batchOutputField.stringValue = $0 } }
    @objc func chooseManualOutput() { chooseDir { self.manualOutputField.stringValue = $0 } }
    @objc func chooseManualRefs() { chooseFiles(types: Array(imageExts)) { self.manualRefs.string = $0.joined(separator: "\n") } }
    @objc func openBatchOutput() { NSWorkspace.shared.open(ensureDir(batchOutputField.stringValue.isEmpty ? config.outputDir : batchOutputField.stringValue)) }
    @objc func openManualOutput() { NSWorkspace.shared.open(ensureDir(manualOutputField.stringValue.isEmpty ? config.outputDir : manualOutputField.stringValue)) }
    @objc func stopAction() { stopRequested = true; appendLog("⏸️ 已请求停止，等待当前请求结束") }

    func chooseFile(types: [String], cb: @escaping (String)->Void) { let p = NSOpenPanel(); p.canChooseFiles = true; p.canChooseDirectories = false; p.allowsMultipleSelection = false; p.allowedFileTypes = types; if p.runModal() == .OK, let u = p.url { cb(u.path) } }
    func chooseFiles(types: [String], cb: @escaping ([String])->Void) { let p = NSOpenPanel(); p.canChooseFiles = true; p.canChooseDirectories = false; p.allowsMultipleSelection = true; p.allowedFileTypes = types; if p.runModal() == .OK { cb(p.urls.map{ $0.path }) } }
    func chooseDir(cb: @escaping (String)->Void) { let p = NSOpenPanel(); p.canChooseFiles = false; p.canChooseDirectories = true; p.allowsMultipleSelection = false; if p.runModal() == .OK, let u = p.url { cb(u.path) } }

    @objc func importBatchAction() {
        let excel = excelField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if excel.isEmpty { alert("请先选择 Excel 模板"); return }
        guard let script = Bundle.main.resourceURL?.appendingPathComponent("parse_xlsx.py") else { alert("缺少解析脚本"); return }
        let process = Process(); process.executableURL = URL(fileURLWithPath: "/usr/bin/python3"); process.arguments = [script.path, excel, imageDirField.stringValue]
        let pipe = Pipe(); process.standardOutput = pipe; process.standardError = pipe
        do { try process.run(); process.waitUntilExit(); let data = pipe.fileHandleForReading.readDataToEndOfFile();
            if let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any], let ok = obj["ok"] as? Bool, ok, let arr = obj["tasks"] as? [[String: Any]] {
                let d = try JSONSerialization.data(withJSONObject: arr); self.tasks = try JSONDecoder().decode([BatchTask].self, from: d)
                tableView.reloadData(); let good = tasks.filter{ $0.error.isEmpty }.count; summaryLabel.stringValue = "已导入 \(tasks.count) 行；可提交 \(good)；异常 \(tasks.count-good)。固定模型：\(modelName)"; appendLog("📥 导入完成：\(tasks.count) 行")
            } else { let s = String(data: data, encoding: .utf8) ?? ""; alert("导入失败：\(s)") }
        } catch { alert("导入失败：\(error.localizedDescription)") }
    }

    @objc func startBatchAction() {
        saveConfig(); if isRunning { alert("已有任务正在运行"); return }
        if tasks.isEmpty { alert("请先导入任务"); return }
        stopRequested = false; isRunning = true; progress.doubleValue = 0
        let outDir = ensureDir(batchOutputField.stringValue.isEmpty ? config.outputDir : batchOutputField.stringValue)
        DispatchQueue.global(qos: .userInitiated).async { self.runBatch(outDir: outDir) }
    }

    func runBatch(outDir: URL) {
        defer { DispatchQueue.main.async { self.isRunning = false } }
        do {
            let client = try APIClient(config: config)
            var expanded: [(Int, BatchTask, Int)] = []
            for (i,t) in tasks.enumerated() where t.error.isEmpty { for r in 1...max(1,t.repeatCount) { expanded.append((i,t,r)) } }
            if expanded.isEmpty { alert("没有可提交的任务"); return }
            appendLog("🚀 开始批量提交：\(expanded.count) 个生成请求")
            var done = 0
            for (pos,item) in expanded.enumerated() {
                if stopRequested { break }
                let (idx,t,repeatIdx) = item
                t.status = "生成中 \(repeatIdx)/\(t.repeatCount)"; updateTaskRow(idx)
                appendLog("📤 [\(pos+1)/\(expanded.count)] 行 \(t.rowNo)，输出名：\(t.nameStem)")
                do {
                    let saved = try submitAndDownload(client: client, prompt: t.prompt, aspect: t.aspect, refs: t.refPaths, outDir: outDir, stem: t.nameStem, task: t)
                    t.outputs.append(saved.path); t.status = "已完成"; appendLog("✅ [\(pos+1)/\(expanded.count)] 已下载：\(saved.lastPathComponent)")
                } catch { t.status = "失败"; t.error = error.localizedDescription; appendLog("❌ [\(pos+1)/\(expanded.count)] 失败：\(error.localizedDescription)") }
                done += 1; DispatchQueue.main.async { self.progress.doubleValue = Double(done) / Double(expanded.count) * 100; self.tableView.reloadData() }
            }
            appendLog(stopRequested ? "⏹️ 批量已停止" : "🎉 批量完成")
        } catch { appendLog("❌ 批量异常：\(error.localizedDescription)"); alert("批量异常：\(error.localizedDescription)") }
    }

    @objc func startManualAction() {
        saveConfig(); if isRunning { alert("已有任务正在运行"); return }
        let prompt = manualPrompt.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if prompt.isEmpty { alert("请填写提示词"); return }
        let refs = manualRefs.string.components(separatedBy: .newlines).map{ $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter{ !$0.isEmpty }
        let aspect = manualAspect.titleOfSelectedItem ?? "auto"
        let outDir = ensureDir(manualOutputField.stringValue.isEmpty ? config.outputDir : manualOutputField.stringValue)
        let stem = sanitizeFileName(refs.first.map{ URL(fileURLWithPath: $0).deletingPathExtension().lastPathComponent } ?? "manual_\(Int(Date().timeIntervalSince1970))")
        stopRequested = false; isRunning = true; manualStatus.stringValue = "正在提交..."
        DispatchQueue.global(qos: .userInitiated).async {
            defer { DispatchQueue.main.async { self.isRunning = false } }
            do { let client = try APIClient(config: self.config); let saved = try self.submitAndDownload(client: client, prompt: prompt, aspect: aspect, refs: refs, outDir: outDir, stem: stem, task: nil); self.appendLog("✅ 手动任务完成：\(saved.path)"); DispatchQueue.main.async { self.manualStatus.stringValue = "完成：\(saved.path)" } }
            catch { self.appendLog("❌ 手动任务失败：\(error.localizedDescription)"); DispatchQueue.main.async { self.manualStatus.stringValue = "失败：\(error.localizedDescription)" } }
        }
    }

    func submitAndDownload(client: APIClient, prompt: String, aspect: String, refs: [String], outDir: URL, stem: String, task: BatchTask?) throws -> URL {
        let resp = try client.submit(prompt: prompt, aspect: aspect, refs: refs)
        var urls = collectURLs(resp)
        if let first = urls.first { return try client.download(urlString: first, outDir: outDir, stem: stem) }
        guard let taskID = extractTaskID(resp) else { throw NSError(domain: appName, code: 8, userInfo: [NSLocalizedDescriptionKey: "响应中没有任务ID或图片链接"]) }
        task?.taskIds.append(taskID); appendLog("🕒 任务ID：\(taskID)，等待生成...")
        let start = Date(); let interval = max(2, config.pollInterval); let timeout = max(60, config.pollTimeout)
        while !stopRequested {
            if Int(Date().timeIntervalSince(start)) > timeout { throw NSError(domain: appName, code: 9, userInfo: [NSLocalizedDescriptionKey: "等待超过 \(timeout) 秒，任务ID：\(taskID)"]) }
            let q = try client.query(taskID: taskID); let st = extractStatus(q); urls = collectURLs(q)
            if let first = urls.first { return try client.download(urlString: first, outDir: outDir, stem: stem) }
            if doneStatus(st) { throw NSError(domain: appName, code: 10, userInfo: [NSLocalizedDescriptionKey: "任务已完成，但响应中没有图片链接"]) }
            if failStatus(st) { let msg = findFirst(q, keys: ["error","message"]).map{ String(describing: $0) } ?? "任务失败"; throw NSError(domain: appName, code: 11, userInfo: [NSLocalizedDescriptionKey: msg]) }
            Thread.sleep(forTimeInterval: TimeInterval(interval))
        }
        throw NSError(domain: appName, code: 12, userInfo: [NSLocalizedDescriptionKey: "已停止"])
    }

    func updateTaskRow(_ idx: Int) { DispatchQueue.main.async { self.tableView.reloadData(forRowIndexes: IndexSet(integer: idx), columnIndexes: IndexSet(integersIn: 0..<self.tableView.numberOfColumns)) } }
}


let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
