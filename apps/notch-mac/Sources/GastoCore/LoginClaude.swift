import Foundation

/// Se o Claude tem login neste Mac, para a tela do Brainstorm. Não decide a fila (`PresencaClaude`).
///
/// Junta três fontes: `claude auth status`, as respostas de verdade e o clique em entrar. O status é
/// local e pode não saber que o login venceu, então uma falha real vale mais que ele até o próximo
/// clique ou resposta. Da saída do comando só se lê se há login: a conta não é guardada nem registrada.
public final class LoginClaude: @unchecked Sendable {
    public enum Estado: Equatable, Sendable {
        /// Claude ausente, tempo esgotado ou saída que não deixa claro.
        case desconhecido
        case conectado, semLogin
    }

    private let consultar: @Sendable () -> Estado
    private let emSegundoPlano: (@escaping @Sendable () -> Void) -> Void
    private let aoMudar: @Sendable (Estado) -> Void

    /// Tudo abaixo só com a `trava`.
    private let trava = NSLock()
    private var atual = Estado.desconhecido
    /// Faltou login numa resposta e o status não sabia.
    private var falhaReal = false
    /// Houve clique e o login ainda não foi confirmado.
    private var esperandoLogin = false
    private var cliques = 0
    /// Sobe com o que vale mais que uma consulta em andamento: o resultado dela já é velho.
    private var versao = 0
    private var consultando = false
    private var consultarDeNovo = false

    /// `consultar` pode bloquear: roda em segundo plano. `aoMudar` chega na thread principal.
    public init(consultar: @escaping @Sendable () -> Estado,
                emSegundoPlano: @escaping (@escaping @Sendable () -> Void) -> Void = {
                    DispatchQueue.global(qos: .userInitiated).async(execute: $0)
                },
                aoMudar: @escaping @Sendable (Estado) -> Void) {
        self.consultar = consultar
        self.emSegundoPlano = emSegundoPlano
        self.aoMudar = aoMudar
    }

    public var estado: Estado {
        trava.lock()
        defer { trava.unlock() }
        return atual
    }

    // MARK: Conferir

    /// Uma consulta por vez. A que já rodava quando a pessoa voltou pode ter lido o estado de antes do
    /// login: nesse caso outra vem em seguida. Nada fica agendado.
    public func conferir(voltouAoApp: Bool = false) {
        trava.lock()
        let comecar = !consultando
        if comecar { consultando = true } else if voltouAoApp { consultarDeNovo = true }
        trava.unlock()
        if comecar { lancar() }
    }

    private func lancar() {
        trava.lock()
        let v = versao
        trava.unlock()
        emSegundoPlano { [self] in
            let r = consultar()
            var repetir = false
            mudar {
                repetir = consultarDeNovo
                consultarDeNovo = false
                consultando = repetir
                if !repetir, v == versao { aplicar(r) }
            }
            if repetir { lancar() }
        }
    }

    private func aplicar(_ r: Estado) {
        switch r {
        case .conectado:
            guard !falhaReal else { return }
            atual = .conectado
            esperandoLogin = false
        case .semLogin:
            atual = .semLogin
            falhaReal = false
        case .desconhecido:
            if !falhaReal { atual = .desconhecido }
        }
    }

    // MARK: O que aconteceu

    /// Chamar ao começar uma pergunta e devolver o número em `faltouLogin`.
    public func comecarPergunta() -> Int {
        trava.lock()
        defer { trava.unlock() }
        return cliques
    }

    /// A pessoa clicou para fazer o login. Só a conferência ou uma resposta prova que ele aconteceu.
    public func pedirLogin() {
        mudar {
            cliques += 1
            versao += 1
            falhaReal = false
            esperandoLogin = true
        }
    }

    public func respondeu() {
        mudar {
            versao += 1
            atual = .conectado
            falhaReal = false
            esperandoLogin = false
        }
    }

    /// Uma resposta falhou por falta de login. A que começou antes do último clique não conta.
    public func faltouLogin(pergunta: Int) {
        mudar {
            guard pergunta == cliques, atual != .semLogin else { return }
            versao += 1
            atual = .semLogin
            falhaReal = !esperandoLogin
        }
    }

    /// O status, lido antes de uma pergunta, disse que não há login.
    public func statusSemLogin() {
        mudar {
            versao += 1
            aplicar(.semLogin)
        }
    }

    private func mudar(_ m: () -> Void) {
        trava.lock()
        let antes = atual
        m()
        let mudou = atual != antes
        trava.unlock()
        // O estado é lido na hora de avisar: dois avisos fora de ordem não deixam o antigo na tela.
        if mudou { DispatchQueue.main.async { self.aoMudar(self.estado) } }
    }

    // MARK: `claude auth status`

    /// Lê o login sem gastar cota. Passado o `limite`, encerra o comando e não espera por ele.
    public static func consultar(_ bin: String?, limite: TimeInterval = 4) -> Estado {
        guard let bin else { return .desconhecido }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: bin)
        p.arguments = ["auth", "status"]
        // Aberto pelo Finder, o app não tem no PATH o que um `claude` instalado por npm usa.
        var ambiente = ProcessInfo.processInfo.environment
        ambiente["PATH"] = "\(NSHomeDirectory())/.local/bin:/opt/homebrew/bin:/usr/local/bin:"
            + (ambiente["PATH"] ?? "/usr/bin:/bin")
        p.environment = ambiente
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        p.standardInput = FileHandle.nullDevice
        let fim = DispatchSemaphore(value: 0), leu = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in fim.signal() }
        guard (try? p.run()) != nil else { return .desconhecido }
        let saida = Saida()
        DispatchQueue.global(qos: .userInitiated).async {
            saida.dados = pipe.fileHandleForReading.readDataToEndOfFile()
            leu.signal()
        }
        let prazo = DispatchTime.now() + limite
        guard fim.wait(timeout: prazo) == .success else {
            p.terminate()
            if fim.wait(timeout: .now() + 0.5) == .timedOut { kill(p.processIdentifier, SIGKILL) }
            return .desconhecido
        }
        guard leu.wait(timeout: prazo) == .success else { return .desconhecido }
        return interpretar(codigo: p.terminationStatus, saida: String(decoding: saida.dados, as: UTF8.self))
    }

    /// Escrita antes do sinal e lida depois dele.
    private final class Saida: @unchecked Sendable { var dados = Data() }

    private struct Status: Decodable { let loggedIn: Bool }

    static func interpretar(codigo: Int32, saida: String) -> Estado {
        guard codigo == 0 else {
            let compacto = saida.lowercased().filter { !$0.isWhitespace }
            return semSessao(saida) || compacto.contains("\"loggedin\":false") ? .semLogin : .desconhecido
        }
        guard let de = saida.firstIndex(of: "{"), let ate = saida.lastIndex(of: "}"), de < ate,
              let lido = try? JSONDecoder().decode(Status.self, from: Data(saida[de...ate].utf8)),
              lido.loggedIn else { return .desconhecido }
        return .conectado
    }

    /// As frases com que os CLIs do Brainstorm dizem que falta login.
    public static func semSessao(_ texto: String) -> Bool {
        let l = texto.lowercased()
        let marcas = ["not logged in", "please run /login", "unauthorized", "not authenticated",
                      "authentication required", "login required", "run /connect", "no credentials"]
        return marcas.contains { l.contains($0) }
    }
}
