import XCTest
@testable import GastoCore

/// «Conferir de novo» em Ajustes: só o clique vai à rede. O processo é falso em todos os testes.
final class ConsultaVersoesCLITests: XCTestCase {
    private static let modulo = URL(fileURLWithPath: "/Applications/Teste.app/Contents/Resources/controle/gasto_lanes/atualizacao_cli.py")

    /// Execução falsa: guarda cada comando e devolve o código pedido.
    private final class Processo: @unchecked Sendable {
        private let trava = NSLock()
        private var guardados: [[String]] = []
        private var naInterface = false
        let codigo: Int32
        /// Com semáforo, o processo só termina quando o teste libera.
        let fim: DispatchSemaphore?
        init(_ codigo: Int32 = 0, fim: DispatchSemaphore? = nil) { self.codigo = codigo; self.fim = fim }
        var comandos: [[String]] { trava.withLock { guardados } }
        var rodouNaInterface: Bool { trava.withLock { naInterface } }
        func rodar(_ executavel: String, _ argumentos: [String]) -> Int32 {
            trava.withLock { guardados.append([executavel] + argumentos); naInterface = naInterface || Thread.isMainThread }
            fim?.wait()
            return codigo
        }
    }

    private func consulta(_ p: Processo, modulo: URL? = modulo) -> ConsultaVersoesCLI {
        ConsultaVersoesCLI(localizar: { modulo }, executar: { p.rodar($0, $1) })
    }

    func testSoOCliqueConsulta() async {
        let p = Processo()
        let c = consulta(p)
        let abrir = await c.pedir(.abrir), voltar = await c.pedir(.voltarAoApp)
        XCTAssertNil(abrir)
        XCTAssertNil(voltar)
        XCTAssertEqual(p.comandos.count, 0)
        let clique = await c.pedir(.clique)
        XCTAssertEqual(clique, .feita)
        XCTAssertEqual(p.comandos.count, 1)
    }

    /// A API não recebe o estado da operação: com ela desligada, o clique consulta do mesmo jeito.
    func testCliqueNaoDependeDaOperacao() async throws {
        let lanes = try PastaTemp()
        try lanes.escrever("enabled", "")
        try lanes.escrever("PAUSE", "")
        let p = Processo()
        let r = await consulta(p).pedir(.clique)
        XCTAssertEqual(r, .feita)
        XCTAssertEqual(p.comandos.count, 1)
        XCTAssertFalse(p.comandos[0].contains { $0.contains(lanes.url.path) })
    }

    /// Vale também para quem sai da seção e volta: a tela nova clica na mesma consulta do app.
    func testDoisCliquesUmProcesso() async {
        let fim = DispatchSemaphore(value: 0)
        let p = Processo(3, fim: fim)
        let c = consulta(p)
        let primeiro = Task { await c.pedir(.clique) }
        while p.comandos.isEmpty { await Task.yield() }
        let abrir = await c.pedir(.abrir)
        XCTAssertNil(abrir, "abrir não espera a consulta")
        let segundo = Task { await c.pedir(.clique) }
        // Só libera o processo com o segundo clique já dentro.
        while await c.esperando == 0 { await Task.yield() }
        XCTAssertEqual(p.comandos.count, 1)
        fim.signal()
        let r1 = await primeiro.value, r2 = await segundo.value
        XCTAssertEqual(r1, .semResposta)
        XCTAssertEqual(r2, .semResposta)
        XCTAssertEqual(p.comandos.count, 1)
        fim.signal()
        let terceiro = await c.pedir(.clique)
        XCTAssertEqual(terceiro, .semResposta)
        XCTAssertEqual(p.comandos.count, 2)
    }

    @MainActor
    func testComandoExato() async {
        let p = Processo()
        _ = await consulta(p).pedir(.clique)
        XCTAssertEqual(p.comandos, [["/usr/bin/python3", "-I", "-B", Self.modulo.path, "--verificar", "--agora"]])
        XCTAssertFalse(p.rodouNaInterface, "a espera pararia a tela")
    }

    func testModuloAusenteOuAtalhoViraAviso() async throws {
        let raiz = try PastaTemp()
        let app = raiz.url.appendingPathComponent("Teste.app")
        let pasta = app.appendingPathComponent("Contents/Resources/controle/gasto_lanes")
        let modulo = pasta.appendingPathComponent("atualizacao_cli.py")
        let fm = FileManager.default
        try fm.createDirectory(at: pasta, withIntermediateDirectories: true)
        let bundle = try XCTUnwrap(Bundle(url: app))
        XCTAssertNil(ConsultaVersoesCLI.moduloDoPacote(bundle), "ausente")

        try Data().write(to: modulo)
        XCTAssertEqual(ConsultaVersoesCLI.moduloDoPacote(bundle)?.lastPathComponent, "atualizacao_cli.py")

        let fora = raiz.url.appendingPathComponent("fora")
        try fm.createDirectory(at: fora, withIntermediateDirectories: true)
        try Data().write(to: fora.appendingPathComponent("atualizacao_cli.py"))
        try fm.removeItem(at: modulo)
        try fm.createSymbolicLink(at: modulo, withDestinationURL: fora.appendingPathComponent("atualizacao_cli.py"))
        XCTAssertNil(ConsultaVersoesCLI.moduloDoPacote(bundle), "atalho no arquivo")
        try fm.removeItem(at: pasta)
        try fm.createSymbolicLink(at: pasta, withDestinationURL: fora)
        XCTAssertNil(ConsultaVersoesCLI.moduloDoPacote(bundle), "atalho na pasta")

        let p = Processo()
        let r = await consulta(p, modulo: ConsultaVersoesCLI.moduloDoPacote(bundle)).pedir(.clique)
        XCTAssertEqual(r, .moduloIndisponivel)
        XCTAssertEqual(p.comandos.count, 0)
    }

    func testCadaCodigoDeSaida() async {
        let casos: [(Int32, ConsultaVersoesCLI.Resultado)] = [
            (0, .feita), (1, .falhou), (2, .moduloIndisponivel), (3, .semResposta), (14, .semResposta), (-1, .falhou)]
        for (codigo, esperado) in casos {
            let r = await consulta(Processo(codigo)).pedir(.clique)
            XCTAssertEqual(r, esperado, "\(codigo)")
        }
        // O limite de 90 s do verificador é um SIGALRM: confere que ele chega aqui como 14.
        XCTAssertEqual(Subprocesso.rodar("/bin/sh", ["-c", "kill -ALRM $$"]).codigo, 14)
    }

    func testAvisoDeCadaResultado() {
        XCTAssertNil(ConsultaVersoesCLI.Resultado.feita.aviso)
        XCTAssertEqual(ConsultaVersoesCLI.Resultado.semResposta.aviso,
                       "Não consegui consultar todas as versões agora. Nas que falharam, vale o último dado, com a data.")
        XCTAssertEqual(ConsultaVersoesCLI.Resultado.moduloIndisponivel.aviso,
                       "O verificador de versões não está no app ou foi recusado. Reinstale o TuttiDash.")
        XCTAssertEqual(ConsultaVersoesCLI.Resultado.falhou.aviso,
                       "A consulta de versões falhou. Vale o último dado gravado.")
    }

    /// O app só acha o módulo se o `build.sh` o copiar e a âncora de integridade o conhecer.
    func testModuloEstaNasListasDoPacote() throws {
        XCTAssertTrue(ScriptsDoBundle.relativos.contains(ConsultaVersoesCLI.relativo))
        let build = try String(contentsOf: Fixtures.raizRepo.appendingPathComponent("apps/notch-mac/build.sh"), encoding: .utf8)
        let laco = try XCTUnwrap(build.split(separator: "\n").first { $0.hasPrefix("for mod in ") })
        XCTAssertTrue(laco.contains(" atualizacao_cli.py"))
        let ancora = try String(contentsOf: Fixtures.raizRepo.appendingPathComponent("tools/integridade-controle.py"), encoding: .utf8)
        XCTAssertTrue(ancora.contains("\"\(ConsultaVersoesCLI.relativo)\""))
    }
}
