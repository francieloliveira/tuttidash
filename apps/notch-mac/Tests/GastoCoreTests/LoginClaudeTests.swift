import XCTest
@testable import GastoCore

/// Uma fila que só anda quando o teste manda.
private final class FilaManual: @unchecked Sendable {
    var tarefas: [@Sendable () -> Void] = []
    func rodarUma() { tarefas.removeFirst()() }
    func rodarTudo() { while !tarefas.isEmpty { rodarUma() } }
}

private final class Status: @unchecked Sendable {
    var agora: LoginClaude.Estado
    var consultas = 0
    init(_ e: LoginClaude.Estado) { agora = e }
}

final class LoginClaudeTests: XCTestCase {
    private let fila = FilaManual()
    private let status = Status(.desconhecido)

    private func novo(_ inicial: LoginClaude.Estado = .desconhecido) -> LoginClaude {
        status.agora = inicial
        let fila = self.fila, status = self.status
        return LoginClaude(consultar: { status.consultas += 1; return status.agora },
                           emSegundoPlano: { fila.tarefas.append($0) }, aoMudar: { _ in })
    }

    private func conferir(_ l: LoginClaude, voltou: Bool = false) {
        l.conferir(voltouAoApp: voltou)
        fila.rodarTudo()
    }

    // MARK: O que `claude auth status` diz (B1, B2, B3)

    func testStatusConectadoSoComSaidaClara() {
        let sim = #"{"loggedIn": true, "authMethod": "x", "email": "a@exemplo.test"}"#
        XCTAssertEqual(LoginClaude.interpretar(codigo: 0, saida: sim), .conectado)
        XCTAssertEqual(LoginClaude.interpretar(codigo: 0, saida: "aviso: versão nova\n" + sim + "\n"), .conectado)
    }

    func testStatusSemLogin() {
        XCTAssertEqual(LoginClaude.interpretar(codigo: 1, saida: #"{ "loggedIn": false, "authMethod": "none" }"#), .semLogin)
        XCTAssertEqual(LoginClaude.interpretar(codigo: 1, saida: "Not logged in"), .semLogin)
    }

    func testStatusAmbiguoNuncaEhConectado() {
        let casos: [(Int32, String)] = [
            (0, ""), (0, "ok"), (0, "{}"), (0, "logged in"),
            (0, #"{"loggedIn": "true"}"#), (0, #"{"loggedIn": 1}"#), (0, #"{"loggedIn": true"#),
            (0, #"{"loggedIn": false}"#),         // código e texto não combinam
            (1, #"{"loggedIn": true}"#), (127, "env: node: No such file or directory"), (1, "unknown command 'auth'"),
        ]
        for (codigo, saida) in casos {
            XCTAssertEqual(LoginClaude.interpretar(codigo: codigo, saida: saida), .desconhecido, "\(codigo) \(saida)")
        }
    }

    // MARK: O comando de verdade (B3, B5)

    private func claudeFalso(_ corpo: String) throws -> String {
        let pasta = FileManager.default.temporaryDirectory.appendingPathComponent("login-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: pasta, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: pasta) }
        let bin = pasta.appendingPathComponent("claude")
        try "#!/bin/sh\n\(corpo)\n".write(to: bin, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: bin.path)
        return bin.path
    }

    func testConsultaSoPedeOStatus() throws {
        let bin = try claudeFalso(#"[ "$*" = "auth status" ] && echo '{"loggedIn": true}'"#)
        XCTAssertEqual(LoginClaude.consultar(bin), .conectado)
        let fora = try claudeFalso(#"echo '{"loggedIn": false}'; exit 1"#)
        XCTAssertEqual(LoginClaude.consultar(fora), .semLogin)
    }

    func testClaudeAusenteEhDesconhecido() {
        XCTAssertEqual(LoginClaude.consultar(nil), .desconhecido)
        XCTAssertEqual(LoginClaude.consultar("/nao/existe/claude"), .desconhecido)
    }

    /// Nem quem ignora o pedido de parar, nem um filho que segura a saída, prendem a conferência.
    func testTempoEsgotadoEhDesconhecidoENaoPrende() throws {
        let casos = [#"trap '' TERM; echo '{"loggedIn": true}'; while :; do sleep 0.1; done"#,
                     #"echo '{"loggedIn": true}'; sleep 5 &"#]
        for corpo in casos {
            let inicio = Date()
            XCTAssertEqual(LoginClaude.consultar(try claudeFalso(corpo), limite: 0.5), .desconhecido)
            XCTAssertLessThan(Date().timeIntervalSince(inicio), 3)
        }
    }

    // MARK: O que a tela mostra

    func testComecaDesconhecido() {
        XCTAssertEqual(novo(.conectado).estado, .desconhecido)
    }

    func testLoginConfirmadoAparece() {
        let l = novo(.conectado)
        conferir(l)
        XCTAssertEqual(l.estado, .conectado)
    }

    /// B4: clique, login no Terminal, volta ao app.
    func testVoltarDoTerminalAtualizaSozinho() {
        let l = novo(.semLogin)
        conferir(l)
        XCTAssertEqual(l.estado, .semLogin)
        l.pedirLogin()
        XCTAssertEqual(l.estado, .semLogin, "o clique não prova login")
        status.agora = .conectado
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .conectado)
    }

    func testLoginFeitoForaDoAppTambemAparece() {
        let l = novo(.semLogin)
        conferir(l)
        l.faltouLogin(pergunta: l.comecarPergunta())
        status.agora = .conectado
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .conectado)
    }

    /// B3: a conferência que não sabe responder tira o «conectado».
    func testDuvidaDepoisDeConectadoNaoFicaConectado() {
        let l = novo(.conectado)
        conferir(l)
        XCTAssertEqual(l.estado, .conectado)
        status.agora = .desconhecido
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .desconhecido)
    }

    /// B6: a falha vale mais que o status, que pode não saber que o login venceu.
    func testFalhaRealVoltaParaSemLoginEFica() {
        let l = novo(.conectado)
        conferir(l)
        l.faltouLogin(pergunta: l.comecarPergunta())
        XCTAssertEqual(l.estado, .semLogin)
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .semLogin, "o status continua dizendo que há login")
        status.agora = .desconhecido
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .semLogin)
        status.agora = .conectado
        l.pedirLogin()
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .conectado)
    }

    func testRespostaDoClaudeConfirmaOLogin() {
        let l = novo()
        l.faltouLogin(pergunta: l.comecarPergunta())
        l.respondeu()
        XCTAssertEqual(l.estado, .conectado)
        conferir(l)
        XCTAssertEqual(l.estado, .desconhecido)
    }

    func testPerguntarAntesDeTerminarOLoginNaoExigeSegundoClique() {
        let l = novo(.conectado)
        conferir(l)
        l.pedirLogin()
        l.faltouLogin(pergunta: l.comecarPergunta())
        XCTAssertEqual(l.estado, .semLogin)
        conferir(l, voltou: true)
        XCTAssertEqual(l.estado, .conectado)
    }

    func testPerguntaDeAntesDoCliqueNaoDesfazOLoginNovo() {
        let l = novo()
        let antiga = l.comecarPergunta()
        l.pedirLogin()
        status.agora = .conectado
        conferir(l, voltou: true)
        l.faltouLogin(pergunta: antiga)
        XCTAssertEqual(l.estado, .conectado)
    }

    // MARK: Quando confere (B5)

    func testPaginaMontadaDuasVezesConsultaUmaVez() {
        let l = novo(.conectado)
        l.conferir()
        l.conferir()
        fila.rodarTudo()
        XCTAssertEqual(status.consultas, 1)
        XCTAssertTrue(fila.tarefas.isEmpty, "nada fica agendado")
    }

    /// A consulta que já rodava pode ter lido o estado de antes do login.
    func testVoltarNoMeioDaConsultaConsultaDeNovo() {
        let l = novo(.semLogin)
        l.conferir()
        l.conferir(voltouAoApp: true)
        l.conferir(voltouAoApp: true)
        fila.rodarUma()
        status.agora = .conectado
        fila.rodarTudo()
        XCTAssertEqual(l.estado, .conectado)
        XCTAssertEqual(status.consultas, 2)
    }

    func testConsultaDeAntesDaFalhaNaoAApaga() {
        let l = novo(.conectado)
        l.conferir()
        l.faltouLogin(pergunta: l.comecarPergunta())
        l.pedirLogin()
        fila.rodarTudo()
        XCTAssertEqual(l.estado, .semLogin, "o resultado é de antes do clique")
    }

    func testConsultaForaDaThreadPrincipalEAvisaNela() {
        let consultou = expectation(description: "consultou"), avisou = expectation(description: "avisou")
        let l = LoginClaude(consultar: {
            XCTAssertFalse(Thread.isMainThread)
            consultou.fulfill()
            return .conectado
        }, aoMudar: {
            XCTAssertTrue(Thread.isMainThread)
            XCTAssertEqual($0, .conectado)
            avisou.fulfill()
        })
        l.conferir()
        wait(for: [consultou, avisou], timeout: 5)
    }

    // MARK: Ligação na tela (sem alvo de teste: a fonte é lida como texto)

    private static let raiz = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()

    private func pagina() throws -> String {
        try String(contentsOf: Self.raiz.appendingPathComponent("Sources/NotchGasto/PaginaBrainstorm.swift"), encoding: .utf8)
    }

    private func trecho(_ inicio: String, ate fim: String) throws -> String {
        let fonte = try pagina()
        let de = try XCTUnwrap(fonte.range(of: inicio), inicio), resto = fonte[de.upperBound...]
        return String(resto[..<(try XCTUnwrap(resto.range(of: fim), fim)).lowerBound])
    }

    func testAPaginaConfereAoAbrirEAoVoltar() throws {
        XCTAssertTrue(try trecho(".onAppear {", ate: ".onChange(of: projetos)").contains("AgenteBrainstorm.login.conferir()"))
        XCTAssertTrue(try trecho("NSApplication.didBecomeActiveNotification)) { _ in", ate: ".task(id:")
            .contains("AgenteBrainstorm.login.conferir(voltouAoApp: true)"))
        XCTAssertEqual(try pagina().components(separatedBy: "login.conferir(").count - 1, 2, "nenhum outro gatilho")
    }

    func testSoOLoginConfirmadoTiraOBotaoDeEntrar() throws {
        let botao = try trecho("private var loginDoClaude: some View {", ate: "\n    // MARK")
        XCTAssertTrue(botao.contains("if sessao.login == .conectado {"))
        XCTAssertTrue(botao.contains("Claude conectado"))
        let resto = try XCTUnwrap(botao.range(of: "} else {"))
        XCTAssertTrue(botao[resto.upperBound...].contains("Entrar no Claude"))
        XCTAssertTrue(botao[resto.upperBound...].contains("sessao.login == .semLogin"))
    }

    /// O clique e a falha chegam ao estado de onde quer que venham: chat, histórias ou assistente do norte.
    func testOAgenteContaAoEstadoOQueAconteceu() throws {
        XCTAssertTrue(try trecho("static func abrirLogin() {", ate: "let script").contains("login.pedirLogin()"))
        XCTAssertTrue(try trecho("private static func lembrar(", ate: "/// Claude sem login").contains("login.respondeu()"))
        let resposta = try trecho("private static func responderSync(", ate: "private static func umaVez(")
        XCTAssertEqual(resposta.components(separatedBy: "login.faltouLogin(pergunta: pergunta)").count - 1, 3)
        XCTAssertTrue(resposta.contains("login.statusSemLogin()"))
    }

    func testTextosNosDoisIdiomas() throws {
        let dados = try Data(contentsOf: Self.raiz.appendingPathComponent("Resources/Localizable.xcstrings"))
        let catalogo = try XCTUnwrap(JSONSerialization.jsonObject(with: dados) as? [String: Any])
        let textos = try XCTUnwrap(catalogo["strings"] as? [String: Any])
        for chave in ["Claude conectado", "Entrar de novo ou trocar de conta…",
                      "O Claude tem login neste Mac. O menu abre o Terminal para entrar de novo ou trocar de conta."] {
            let locais = (textos[chave] as? [String: Any])?["localizations"] as? [String: Any]
            func valor(_ idioma: String) -> String? {
                ((locais?[idioma] as? [String: Any])?["stringUnit"] as? [String: Any])?["value"] as? String
            }
            XCTAssertEqual(valor("pt-BR"), chave)
            XCTAssertNotNil(valor("en"), chave)
            XCTAssertNotEqual(valor("en"), chave)
            XCTAssertTrue(try pagina().contains(chave), "sem uso: \(chave)")
        }
    }
}
