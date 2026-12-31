import XCTest
@testable import GastoCore

final class PresencaClaudeTests: XCTestCase {
    private func fila(_ p: PresencaClaude) -> [String] {
        BrainstormCLI.fila(preferida: "claude", escolhida: nil, claudeFora: p.fora)
    }

    func testFaltaDeLoginSemCliqueTiraOClaude() {
        var p = PresencaClaude()
        XCTAssertEqual(fila(p), ["claude", "opencode"])
        p.faltouLogin()
        XCTAssertEqual(fila(p), ["opencode"])
    }

    func testCliqueTrazOClaudeDeVolta() {
        var p = PresencaClaude()
        p.faltouLogin()
        p.pedirLogin()
        XCTAssertEqual(fila(p), ["claude", "opencode"])
    }

    func testTentarCedoNaoExigeSegundoClique() {
        var p = PresencaClaude()
        p.faltouLogin()
        p.pedirLogin()
        p.faltouLogin()  // tentou antes de concluir o login
        p.faltouLogin()  // e outra vez
        XCTAssertEqual(fila(p), ["claude", "opencode"], "o login pode terminar no mesmo Terminal")
    }

    func testSegundoCliqueFuncionaDeNovo() {
        var p = PresencaClaude()
        p.faltouLogin()
        p.pedirLogin()
        p.respondeu()
        p.faltouLogin()
        p.pedirLogin()
        XCTAssertEqual(fila(p), ["claude", "opencode"])
        p.faltouLogin()
        XCTAssertEqual(fila(p), ["claude", "opencode"])
    }

    func testPerguntaAntigaQueFalhaDepoisDoCliqueNaoTiraOClaude() {
        var p = PresencaClaude()
        // A pergunta começou antes, sem nenhuma falha ainda; a falta de login chega depois do clique.
        p.pedirLogin()
        p.faltouLogin()
        XCTAssertEqual(fila(p), ["claude", "opencode"])
    }

    func testComandoRecusadoDepoisDoCliqueTiraOClaude() {
        var p = PresencaClaude()
        p.pedirLogin()
        p.comandoRecusado()
        XCTAssertEqual(fila(p), ["opencode"])
        p.pedirLogin()
        XCTAssertEqual(fila(p), ["claude", "opencode"], "um clique novo volta a tentar")
    }

    func testDepoisDeResponderNovaFaltaDeLoginTiraOClaude() {
        var p = PresencaClaude()
        p.faltouLogin()
        p.pedirLogin()
        p.respondeu()
        XCTAssertEqual(fila(p), ["claude", "opencode"])
        p.faltouLogin()
        XCTAssertEqual(fila(p), ["opencode"])
    }
}
