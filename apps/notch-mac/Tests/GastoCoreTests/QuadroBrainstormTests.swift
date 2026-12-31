import XCTest
@testable import GastoCore

final class QuadroBrainstormTests: XCTestCase {
    private func quadro(_ cards: [String] = []) -> QuadroBrainstorm<String> {
        var q = QuadroBrainstorm<String>()
        q.cards = cards
        return q
    }

    // MARK: Confirmar antes de substituir

    func testSemCardsGeraDireto() throws {
        var q = quadro()
        XCTAssertNotNil(q.pedirGeracao())
        XCTAssertNil(q.confirmacao)
        XCTAssertEqual(q.fase, .gerando)
    }

    func testComCardsPedeConfirmacaoComAContagem() {
        var q = quadro(["a", "b", "c"])
        XCTAssertNil(q.pedirGeracao(), "não pode gerar antes do sim")
        XCTAssertEqual(q.confirmacao, 3)
        XCTAssertEqual(q.fase, .livre)
    }

    func testCancelarMantemOsCardsComAsEdicoes() {
        var q = quadro(["a", "b"])
        q.cards[1] = "b editado"
        XCTAssertNil(q.pedirGeracao())
        q.cancelarConfirmacao()
        XCTAssertNil(q.confirmacao)
        XCTAssertEqual(q.fase, .livre)
        XCTAssertEqual(q.cards, ["a", "b editado"])
    }

    func testConfirmadoGeraESubstitui() throws {
        var q = quadro(["a", "b"])
        XCTAssertNil(q.pedirGeracao())
        let n = try XCTUnwrap(q.pedirGeracao(confirmado: true))
        XCTAssertNil(q.confirmacao)
        // O alerta avisa que fechou depois do clique: isso não pode desligar a geração.
        q.cancelarConfirmacao()
        XCTAssertEqual(q.fase, .gerando)
        XCTAssertEqual(q.receber(n, ["x"]), .substituidos(1))
        XCTAssertEqual(q.cards, ["x"])
        XCTAssertEqual(q.fase, .livre)
    }

    func testOcupadoNaoComecaOutroTrabalho() {
        var gerando = quadro()
        XCTAssertNotNil(gerando.pedirGeracao())
        XCTAssertNil(gerando.pedirGeracao(confirmado: true))
        XCTAssertFalse(gerando.iniciarEnvio())
        XCTAssertEqual(gerando.fase, .gerando)

        var enviando = quadro(["a"])
        XCTAssertTrue(enviando.iniciarEnvio())
        XCTAssertNil(enviando.pedirGeracao(confirmado: true))
        XCTAssertEqual(enviando.fase, .enviando)
    }

    func testCardsFicamPresosSoDuranteAGeracao() {
        var q = quadro()
        XCTAssertNil(TravaBrainstorm.mexerNosCards(fase: q.fase))
        _ = q.pedirGeracao()
        XCTAssertNotNil(TravaBrainstorm.mexerNosCards(fase: q.fase), "card criado agora seria substituído sem ser contado")
        q.invalidarGeracao()
        XCTAssertNil(TravaBrainstorm.mexerNosCards(fase: q.fase))
        XCTAssertTrue(q.iniciarEnvio())
        XCTAssertNil(TravaBrainstorm.mexerNosCards(fase: q.fase))
    }

    // MARK: Falha mantém os cards

    func testFalhaMantemOsCards() throws {
        var q = quadro(["a", "b editado"])
        let n = try XCTUnwrap(q.pedirGeracao(confirmado: true))
        XCTAssertEqual(q.receber(n, nil), .mantidos)
        XCTAssertEqual(q.cards, ["a", "b editado"])
        XCTAssertEqual(q.fase, .livre)
    }

    func testRespostaSemCardsMantemOsCards() throws {
        var q = quadro(["a", "b editado"])
        let n = try XCTUnwrap(q.pedirGeracao(confirmado: true))
        XCTAssertEqual(q.receber(n, []), .mantidos)
        XCTAssertEqual(q.cards, ["a", "b editado"])
        XCTAssertEqual(q.fase, .livre)
    }

    // MARK: Trocar de repositório

    func testTrocaDuranteAGeracaoDescartaAResposta() throws {
        var q = quadro()
        let n = try XCTUnwrap(q.pedirGeracao())
        q.invalidarGeracao()
        XCTAssertEqual(q.fase, .livre, "a troca libera a tela")
        XCTAssertEqual(q.receber(n, ["do repositório antigo"]), .descartada)
        XCTAssertEqual(q.cards, [])
    }

    func testRespostaAntigaNaoDesligaAGeracaoNova() throws {
        var q = quadro()
        let antiga = try XCTUnwrap(q.pedirGeracao())
        q.invalidarGeracao()
        let nova = try XCTUnwrap(q.pedirGeracao())
        XCTAssertEqual(q.receber(antiga, ["antigo"]), .descartada)
        XCTAssertEqual(q.fase, .gerando)
        XCTAssertEqual(q.receber(nova, ["novo"]), .substituidos(1))
        XCTAssertEqual(q.cards, ["novo"])
    }

    func testTrocaDuranteOEnvioNaoLiberaATela() {
        var q = quadro(["a"])
        XCTAssertTrue(q.iniciarEnvio())
        q.invalidarGeracao()
        XCTAssertEqual(q.fase, .enviando)
        q.terminarEnvio()
        XCTAssertEqual(q.fase, .livre)
    }

    func testRespostaAntigaNaoLiberaATelaDuranteOEnvio() throws {
        var q = quadro()
        let n = try XCTUnwrap(q.pedirGeracao())
        q.invalidarGeracao()
        q.cards = ["a"]
        XCTAssertTrue(q.iniciarEnvio())
        XCTAssertEqual(q.receber(n, ["antigo"]), .descartada)
        XCTAssertEqual(q.fase, .enviando)
        XCTAssertEqual(q.cards, ["a"])
    }

    func testTrocaFechaAConfirmacaoPendente() {
        var q = quadro(["a"])
        XCTAssertNil(q.pedirGeracao())
        q.invalidarGeracao()
        XCTAssertNil(q.confirmacao)
    }
}
