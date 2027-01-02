import CoreServices
import XCTest
@testable import GastoCore

/// Abrir pelo Finder, Launchpad ou Spotlight mostra o painel; o início da sessão não.
final class AberturaDoAppTests: XCTestCase {
    private static let raiz = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()

    /// O mesmo evento que o macOS entrega: `oapp`, com a marca de quem abriu quando há.
    private func evento(_ id: AEEventID = AEEventID(kAEOpenApplication), marca: AEKeyword? = nil) -> NSAppleEventDescriptor {
        let e = NSAppleEventDescriptor(eventClass: AEEventClass(kCoreEventClass), eventID: id,
                                       targetDescriptor: nil, returnID: AEReturnID(kAutoGenerateReturnID),
                                       transactionID: AETransactionID(kAnyTransactionID))
        if let marca {
            e.setParam(NSAppleEventDescriptor(enumCode: marca), forKeyword: AEKeyword(keyAEPropData))
        }
        return e
    }

    private func mostra(_ e: NSAppleEventDescriptor?, _ argumentos: [String] = [], primeira: Bool = false) -> Bool {
        AberturaDoApp.mostraPainel(evento: e, argumentos: ["TuttiDash"] + argumentos, primeiraAbertura: primeira)
    }

    // MARK: A2 e A3

    func testAbrirPeloFinderMostraOPainel() {
        XCTAssertTrue(mostra(evento()))
    }

    func testInicioDaSessaoFicaSoNaBarraDeMenus() {
        XCTAssertFalse(mostra(evento(marca: keyAELaunchedAsLogInItem)))
        XCTAssertFalse(mostra(evento(marca: keyAELaunchedAsServiceItem)))
    }

    func testSemSaberQuemAbriuFicaDiscreto() {
        XCTAssertFalse(mostra(nil))
        XCTAssertFalse(mostra(evento(AEEventID(kAEOpenDocuments))))
    }

    /// `--expandido` e `--foto` conferem o notch: não abrem o painel por cima.
    func testOpcaoDeLinhaDeComandoDecideSozinha() {
        XCTAssertFalse(mostra(evento(), ["--expandido"]))
        XCTAssertFalse(mostra(evento(), ["--foto", "a.png"]))
        XCTAssertTrue(mostra(evento(), ["--painel"]))
        XCTAssertTrue(mostra(evento(marca: keyAELaunchedAsLogInItem), ["--foto-painel", "a.png"]))
    }

    /// A configuração inicial já está na tela, e o painel a cobriria.
    func testPrimeiraAberturaFicaComAConfiguracaoInicial() {
        XCTAssertFalse(mostra(evento(), primeira: true))
    }

    // MARK: A1

    func testReabrirComOPainelFechadoMostraOPainel() {
        XCTAssertTrue(AberturaDoApp.mostraPainelAoReabrir(painelNaTela: false))
    }

    func testReabrirComOPainelNaTelaDeixaAJanelaComoEsta() {
        XCTAssertFalse(AberturaDoApp.mostraPainelAoReabrir(painelNaTela: true))
    }

    // MARK: Ligação no app (sem alvo de teste: a fonte é lida como texto)

    private func corpo(_ inicio: String, ate fim: String) throws -> String {
        let fonte = try String(contentsOf: Self.raiz.appendingPathComponent("Sources/NotchGasto/AppDelegate.swift"),
                               encoding: .utf8)
        let de = try XCTUnwrap(fonte.range(of: inicio)), resto = fonte[de.upperBound...]
        return String(resto[..<(try XCTUnwrap(resto.range(of: fim))).lowerBound])
    }

    func testOAppPerguntaAEstasRegras() throws {
        let abrir = try corpo("func applicationDidFinishLaunching", ate: "func applicationWillTerminate")
        // O evento só existe durante a chamada: lido depois de um `Task`, viria vazio.
        XCTAssertTrue(abrir.contains("evento: NSAppleEventManager.shared().currentAppleEvent"))
        XCTAssertTrue(abrir.contains("AberturaDoApp.mostraPainel("))
        let reabrir = try corpo("func applicationShouldHandleReopen", ate: "// MARK: Dados")
        XCTAssertTrue(reabrir.contains("AberturaDoApp.mostraPainelAoReabrir("))
        XCTAssertFalse(reabrir.contains("activationPolicy"), "com o painel fechado o app é .accessory e o clique se perde")
    }
}
