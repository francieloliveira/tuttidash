import XCTest
@testable import GastoCore

final class TravaBrainstormTests: XCTestCase {
    // MARK: Cada trava tem o seu motivo; ação liberada não tem motivo

    func testMotivoDeGerarHistorias() {
        XCTAssertNil(TravaBrainstorm.gerarHistorias(ideia: "um painel", reescrevendo: false, fase: .livre))
        let motivos = [
            TravaBrainstorm.gerarHistorias(ideia: " \n", reescrevendo: false, fase: .livre),
            TravaBrainstorm.gerarHistorias(ideia: "um painel", reescrevendo: true, fase: .livre),
            TravaBrainstorm.gerarHistorias(ideia: "um painel", reescrevendo: false, fase: .gerando),
            TravaBrainstorm.gerarHistorias(ideia: "um painel", reescrevendo: false, fase: .enviando),
        ]
        XCTAssertEqual(Set(motivos.compactMap { $0 }).count, 4)
    }

    func testMotivoDeGerarIdeia() {
        XCTAssertNil(TravaBrainstorm.gerarIdeia(temNovidade: true, reescrevendo: false, respondendo: false))
        let motivos = [
            TravaBrainstorm.gerarIdeia(temNovidade: false, reescrevendo: false, respondendo: false),
            TravaBrainstorm.gerarIdeia(temNovidade: true, reescrevendo: true, respondendo: false),
            TravaBrainstorm.gerarIdeia(temNovidade: true, reescrevendo: false, respondendo: true),
        ]
        XCTAssertEqual(Set(motivos.compactMap { $0 }).count, 3)
    }

    func testMotivoDeEnviarMensagem() {
        XCTAssertNil(TravaBrainstorm.enviarMensagem(texto: "oi", respondendo: false))
        let vazia = TravaBrainstorm.enviarMensagem(texto: "  ", respondendo: false)
        let respondendo = TravaBrainstorm.enviarMensagem(texto: "oi", respondendo: true)
        XCTAssertNotNil(vazia)
        XCTAssertNotNil(respondendo)
        XCTAssertNotEqual(vazia, respondendo)
    }

    func testMotivoDeAprovar() {
        XCTAssertNil(TravaBrainstorm.aprovar(marcados: 2, incompletos: 0, fase: .livre))
        let motivos = [
            TravaBrainstorm.aprovar(marcados: 0, incompletos: 0, fase: .livre),
            TravaBrainstorm.aprovar(marcados: 2, incompletos: 1, fase: .livre),
            TravaBrainstorm.aprovar(marcados: 2, incompletos: 0, fase: .gerando),
            TravaBrainstorm.aprovar(marcados: 2, incompletos: 0, fase: .enviando),
        ]
        XCTAssertEqual(Set(motivos.compactMap { $0 }).count, 4)
    }

    func testMotivoDeMexerNosCards() {
        XCTAssertNil(TravaBrainstorm.mexerNosCards(fase: .livre))
        XCTAssertNotNil(TravaBrainstorm.mexerNosCards(fase: .gerando))
        XCTAssertNil(TravaBrainstorm.mexerNosCards(fase: .enviando), "no envio continua como era")
    }

    // MARK: O motivo não esconde o resultado nem o erro

    func testMotivoTomaOLugarSoDoStatusParado() {
        XCTAssertEqual(TravaBrainstorm.linhas(status: "Pronto", parado: "Pronto", motivo: "falta a ideia"),
                       .init(status: nil, motivo: "falta a ideia"))
        XCTAssertEqual(TravaBrainstorm.linhas(status: "Falha no envio", parado: "Pronto", motivo: "marque um card"),
                       .init(status: "Falha no envio", motivo: "marque um card"))
        XCTAssertEqual(TravaBrainstorm.linhas(status: "Pronto", parado: "Pronto", motivo: nil),
                       .init(status: "Pronto", motivo: nil))
        XCTAssertEqual(TravaBrainstorm.linhas(status: "Gerando", parado: "Pronto", motivo: "Gerando"),
                       .init(status: nil, motivo: "Gerando"), "texto igual não aparece duas vezes")
    }

    // MARK: Login

    func testFaltaDeLoginEhReconhecidaPeloTipo() {
        struct Outro: LocalizedError {
            var errorDescription: String? { "Claude sem sessão: not logged in" }
        }
        XCTAssertTrue(FalhaBrainstorm.ehFaltaDeLogin(FalhaBrainstorm.semLogin))
        XCTAssertFalse(FalhaBrainstorm.ehFaltaDeLogin(Outro()), "o texto parecido não conta")
        XCTAssertFalse(FalhaBrainstorm.ehFaltaDeLogin(FalhaBrainstorm.saida(1, "Claude sem sessão")))
        XCTAssertFalse(FalhaBrainstorm.ehFaltaDeLogin(FalhaBrainstorm.semClaude))
    }

    func testMensagemDeLoginMandaClicarNoBotao() {
        let m = FalhaBrainstorm.semLogin.localizedDescription
        XCTAssertTrue(m.contains("Entrar no Claude"), m)
        XCTAssertFalse(m.contains("O Terminal abre"), m)
    }
}
