import SwiftUI
import AppKit
#if ZUN_UPDATES
import Sparkle
#endif

private struct Status: Decodable {
    struct Telemetry: Decodable {
        let gpu_c: Double?
        let fans_rpm: [Double]?
        let swap_bytes: UInt64?
        let decode_target: Int?
    }
    let state: String
    var model: String?
    var profile: String?
    var port: Int?
    var telemetry: Telemetry?
}

private enum Local {
    static let home = FileManager.default.homeDirectoryForCurrentUser
    static let cli = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/zun")
    static let endpoint = "http://127.0.0.1:8003/v1"

    static func command(_ args: [String]) -> Process {
        let p = Process()
        p.executableURL = cli
        p.arguments = args
        p.environment = ["HOME": home.path, "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                         "TMPDIR": NSTemporaryDirectory(), "MIRAI_FILE_LOG": "0"]
        p.standardInput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        return p
    }

    static func query(_ args: [String], allowBlocked: Bool = false) async throws -> Data {
        try await Task.detached {
            let p = command(args)
            let pipe = Pipe()
            p.standardOutput = pipe
            try p.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            guard p.terminationReason == .exit,
                  p.terminationStatus == 0 || (allowBlocked && p.terminationStatus == 1)
            else { throw Failure.unavailable }
            return data
        }.value
    }

    enum Failure: Error { case unavailable, rejected }
    final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest,
                        completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }
    static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        config.urlCache = nil
        config.timeoutIntervalForResource = 90
        return URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    }()
}

private struct Preflight: Decodable {
    struct Estimate: Decodable {
        struct Scenario: Decodable { let margin_gib: Double? }
        let scenarios: [Scenario]
    }
    let status: String
    let problems: [String]
    let memory_estimate: Estimate?

    var summary: String {
        let margin = memory_estimate?.scenarios.first?.margin_gib
        if status == "PREFLIGHT_OK", problems.isEmpty, let margin, margin > 0 {
            return String(format: "Файлы проверены. Запас памяти для 4K: %.2f ГиБ.", margin)
        }
        if problems.contains(where: { $0.hasPrefix("missing files:") }) {
            return "Не хватает файлов модели. Проверьте её папку в ~/Models."
        }
        if let margin, margin < 0 {
            return String(format: "Для 4K с резервом не хватает %.2f ГиБ памяти.", -margin)
        }
        if problems.contains(where: { $0.hasPrefix("insufficient or unknown") }) {
            return "Не удалось подтвердить достаточный запас памяти для 4K."
        }
        return "Проверка не пройдена. Проверьте формат весов и версию движка."
    }
}

private struct Turn: Codable, Identifiable {
    let role: String
    let content: String
    let id = UUID()
    enum CodingKeys: String, CodingKey { case role, content }
}

@MainActor private final class Controller: ObservableObject {
    #if ZUN_UPDATES
    let updates = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: nil, userDriverDelegate: nil)
    #endif
    @Published var status = Status(state: "checking")
    @Published var selection = "inkling"
    @Published var profile = "eco"
    @Published var error = ""
    @Published var stopping = false
    @Published var launching = false
    @Published var turns: [Turn] = []
    @Published var prompt = ""
    @Published var asking = false
    @Published var effort = "default"
    @Published var checkingModel = false
    @Published var diagnostic = ""
    @Published var chat = false
    @Published var copied = false
    private var child: Process?
    private var refreshing = false
    private var request: Task<Void, Never>?
    private var revision = 0

    var ready: Bool { status.state == "ready" && status.port == 8003 && !stopping }
    var ownsServer: Bool { child != nil }
    var idle: Bool { status.state == "stopped" && child == nil && !launching && !stopping }
    var label: String {
        if stopping { return "Остановка" }
        if launching { return "Загрузка" }
        switch status.state {
        case "ready": return "Готов"
        case "loading": return "Загрузка"
        case "stopped": return "Выключен"
        case "checking": return "Проверка"
        default: return "Нет связи"
        }
    }

    func cancelRequest() {
        revision += 1
        request?.cancel()
        request = nil
        asking = false
    }

    func clear() {
        cancelRequest()
        turns = []
        prompt = ""
    }

    func refresh() async {
        guard !refreshing else { return }
        refreshing = true
        defer { refreshing = false }
        do {
            let data = try await Local.query(["status"])
            let next = try JSONDecoder().decode(Status.self, from: data)
            if status.model != nil && next.model != status.model { clear() }
            status = next
            if next.state != "stopped" { launching = false }
            if next.state == "stopped" && child == nil { stopping = false }
        } catch { status = Status(state: "unavailable") }
    }

    func checkModel() async {
        guard idle, !checkingModel else { return }
        checkingModel = true
        diagnostic = ""
        error = ""
        defer { checkingModel = false }
        do {
            let data = try await Local.query(["start", selection, "--" + profile, "--dry-run"], allowBlocked: true)
            // The CLI prints a one-line banner before its JSON report.
            guard let newline = data.firstIndex(of: 10) else { throw Local.Failure.unavailable }
            let report = try JSONDecoder().decode(Preflight.self, from: data.dropFirst(newline + 1))
            if idle { diagnostic = report.summary }
        } catch {
            self.error = "Проверка не выполнена. Проверьте установку ZUN и Python 3."
        }
    }

    func start() {
        guard idle, !checkingModel else { return }
        diagnostic = ""
        clear()
        error = ""
        launching = true
        let p = Local.command(["start", selection, "--" + profile])
        p.terminationHandler = { [weak self] process in
            Task { @MainActor in
                guard let self, self.child === process else { return }
                if !self.stopping && process.terminationStatus != 0 {
                    self.error = "Запуск или работа прерваны. Проверьте память и температуру через zun start \(self.selection) --\(self.profile) --dry-run."
                }
                self.child = nil
                self.launching = false
                self.stopping = false
                await self.refresh()
            }
        }
        do {
            child = p
            try p.run()
        } catch {
            child = nil
            launching = false
            self.error = "Не удалось запустить встроенный ZUN."
        }
    }

    func stop() async {
        guard !stopping else { return }
        stopping = true
        clear()
        do {
            let data = try await Local.query(["stop"])
            let reply = try JSONDecoder().decode(Status.self, from: data)
            if reply.state == "stopped", let child, child.isRunning { child.terminate() }
        } catch {
            self.error = "Не удалось остановить сервер. Проверьте zun status."
            stopping = false
        }
        await refresh()
    }

    func send() {
        let text = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard ready, !asking, !text.isEmpty, let model = status.model else { return }
        error = ""
        asking = true
        let history = turns + [Turn(role: "user", content: text)]
        let version = revision
        let level = effort
        request = Task {
            defer { if version == revision { asking = false; request = nil } }
            do {
                try Task.checkCancellation()
                let statusData = try await Local.query(["status"])
                let current = try JSONDecoder().decode(Status.self, from: statusData)
                try Task.checkCancellation()
                guard current.state == "ready", current.model == model, current.port == 8003 else {
                    throw Local.Failure.unavailable
                }
                var req = URLRequest(url: URL(string: Local.endpoint + "/chat/completions")!)
                req.httpMethod = "POST"
                req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                struct Body: Encodable {
                    let model: String
                    let messages: [Turn]
                    let max_tokens = 512
                    let reasoning_effort: String
                    let stream = false
                }
                struct Reply: Decodable {
                    struct Choice: Decodable {
                        struct Message: Decodable { let content: String? }
                        let message: Message
                        let finish_reason: String?
                    }
                    let choices: [Choice]
                }
                req.httpBody = try JSONEncoder().encode(Body(model: model, messages: history, reasoning_effort: level))
                let (data, response) = try await Local.session.data(for: req)
                guard version == revision else { return }
                guard (response as? HTTPURLResponse)?.statusCode == 200,
                      let choice = try JSONDecoder().decode(Reply.self, from: data).choices.first,
                      let answer = choice.message.content, !answer.isEmpty else { throw Local.Failure.rejected }
                prompt = ""
                turns = history + [Turn(role: "assistant", content: answer)]
                if choice.finish_reason == "length" { error = "Ответ ограничен 512 токенами." }
            } catch {
                guard version == revision else { return }
                self.error = "Нет ответа. Проверьте сервер или начните новый чат: возможно, достигнут лимит токенов."
            }
        }
    }
}

private struct Panel: View {
    @ObservedObject var app: Controller

    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack {
                Image(nsImage: Mark.menu)
                Text("ZUN").font(.title2.bold())
                Menu {
                    #if ZUN_UPDATES
                    Toggle("Проверять обновления", isOn: Binding(
                        get: { app.updates.updater.automaticallyChecksForUpdates },
                        set: { app.updates.updater.automaticallyChecksForUpdates = $0 }
                    ))
                    Button("Проверить сейчас…") { app.updates.checkForUpdates(nil) }.disabled(!app.idle)
                    #else
                    Text("Локальная сборка · обновления отключены")
                    #endif
                    Button("Открыть папку моделей") {
                        let directory = Local.home.appendingPathComponent("Models")
                        do {
                            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
                            NSWorkspace.shared.open(directory)
                        } catch { app.error = "Не удаётся открыть ~/Models." }
                    }
                    Link("ZUN на GitHub", destination: URL(string: "https://github.com/AleksandrSabelnikov/zun")!)
                } label: { Image(systemName: "gearshape") }
                .menuStyle(.borderlessButton).fixedSize().help("Настройки и обновления")
                Spacer()
                Circle().fill(app.ready ? Color.green : app.idle ? .secondary : .orange).frame(width: 8, height: 8)
                Text(app.label).font(.callout)
            }
            Picker("", selection: $app.chat) {
                Text("Сервер").tag(false)
                Text("Мини-чат").tag(true)
            }.pickerStyle(.segmented).labelsHidden()
            if app.chat { conversation } else { controls.disabled(app.checkingModel) }
            if !app.error.isEmpty { Text(app.error).font(.caption).foregroundStyle(.orange).textSelection(.enabled) }
            Divider()
            HStack {
                Button(app.copied ? "API скопирован" : "Скопировать API") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(Local.endpoint, forType: .string)
                    app.copied = true
                }.buttonStyle(.link).help(Local.endpoint)
                Spacer()
                Button("Выйти из панели") { NSApp.terminate(nil) }.buttonStyle(.plain)
                    .disabled(app.ownsServer)
                    .help("Сначала остановите сервер")
            }.font(.caption)
        }
        .frame(width: 332).padding(18)
        .task {
            app.copied = false
            while !Task.isCancelled {
                await app.refresh()
                do { try await Task.sleep(for: .seconds(app.idle ? 5 : 2)) } catch { break }
            }
        }
    }

    @ViewBuilder var controls: some View {
        if app.idle {
            Picker("Модель", selection: $app.selection) {
                Text("Inkling 2 Mini · ZUN Q4").tag("inkling")
                Text("Qwen4 · Mirai-M").tag("qwen4")
            }.onChange(of: app.selection) { app.diagnostic = ""; app.error = "" }
            Picker("Профиль", selection: $app.profile) {
                Text("Eco").tag("eco")
                Text("Quiet").tag("quiet")
                Text("Performance").tag("performance")
            }.pickerStyle(.segmented).labelsHidden()
            Text(app.selection == "inkling" ? "Контекст 4K · без DFlare" : "Qwen4 Uncensored · DFlash")
                .font(.caption).foregroundStyle(.secondary)
            Button { app.start() } label: {
                Label("Запустить модель", systemImage: "play.fill").frame(maxWidth: .infinity)
            }.buttonStyle(.borderedProminent).tint(.teal).controlSize(.large)
            Button(app.checkingModel ? "Проверка…" : "Проверить без запуска") {
                Task { await app.checkModel() }
            }.buttonStyle(.link)
            if !app.diagnostic.isEmpty {
                Text(app.diagnostic).font(.caption).fixedSize(horizontal: false, vertical: true)
            }
        } else {
            Text(app.status.model ?? "ZUN · localhost").font(.headline).fixedSize(horizontal: false, vertical: true)
            if let t = app.status.telemetry {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                    GridRow {
                        metric("GPU", t.gpu_c.map { String(format: "%.1f °C", $0) })
                        metric("Вентиляторы", t.fans_rpm?.max().map { "\(Int($0)) об/мин" })
                    }
                    GridRow {
                        metric("Swap", t.swap_bytes.map { "\($0 / 1048576) МиБ" })
                        metric("Цель · \(app.status.profile?.capitalized ?? "")", t.decode_target.map { "\($0) ток/с" })
                    }
                }
            }
            if app.status.state == "unavailable" {
                Text("Проверьте установку ZUN.app").foregroundStyle(.secondary)
            } else if app.status.state != "checking" {
                Button(role: .destructive) { Task { await app.stop() } } label: {
                    Label("Остановить сервер", systemImage: "stop.fill").frame(maxWidth: .infinity)
                }.controlSize(.large).disabled(app.stopping)
            }
        }
    }

    func metric(_ title: String, _ value: String?) -> some View {
        VStack(alignment: .leading) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(value ?? "—").monospacedDigit().font(.headline)
        }.frame(maxWidth: .infinity, alignment: .leading).padding(10)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 10))
    }

    @ViewBuilder var conversation: some View {
        if app.ready {
            HStack {
                Picker("Рассуждения", selection: $app.effort) {
                    Text("Авто").tag("default")
                    Text("Без рассуждений").tag("disabled")
                    Text("Низкий").tag("low")
                    Text("Средний").tag("medium")
                    Text("Высокий").tag("high")
                }.disabled(app.asking)
                Spacer()
                Button("Новый чат") { app.clear(); app.error = "" }.disabled(app.asking)
            }
            ScrollViewReader { reader in
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(app.turns) { turn in
                            VStack(alignment: .leading) {
                                Text(turn.role == "user" ? "Вы" : "ZUN").font(.caption.bold()).foregroundStyle(.teal)
                                Text(verbatim: turn.content).textSelection(.enabled)
                            }.frame(maxWidth: .infinity, alignment: .leading).id(turn.id)
                        }
                    }
                }.frame(height: 220).onChange(of: app.turns.count) {
                    if let id = app.turns.last?.id { reader.scrollTo(id, anchor: .bottom) }
                }
            }
            HStack {
                TextField("Сообщение", text: $app.prompt).onSubmit { app.send() }.disabled(app.asking)
                if app.asking {
                    ProgressView().controlSize(.small)
                    Button { app.cancelRequest() } label: { Image(systemName: "xmark.circle") }
                        .help("Отменить ожидание ответа").keyboardShortcut(.cancelAction)
                }
                else { Button { app.send() } label: { Image(systemName: "arrow.up.circle.fill") }.help("Отправить") }
            }
        } else {
            Button("Перейти к запуску модели") { app.chat = false }
        }
    }
}

@main struct Entry {
    @MainActor static func main() throws {
        if CommandLine.arguments.count == 3 && CommandLine.arguments[1] == "--export-icons" {
            try Mark.export(to: URL(fileURLWithPath: CommandLine.arguments[2]))
            return
        }
        ZunMenu.main()
    }
}

private struct ZunMenu: App {
    @StateObject private var controller = Controller()
    var body: some Scene {
        MenuBarExtra {
            Panel(app: controller)
        } label: {
            Image(nsImage: Mark.menu).accessibilityLabel("ZUN")
        }.menuBarExtraStyle(.window)
    }
}
