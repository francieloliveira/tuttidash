import XCTest
@testable import GastoCore

/// O app (`NotchGasto`) não tem alvo de teste: aqui a fonte dele é lida como texto.
final class TextosBrainstormTests: XCTestCase {
    private static let raiz = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()

    /// (arquivo, linha) sem os comentários de linha inteira.
    private func linhasDeCodigo() throws -> [(arquivo: String, texto: String)] {
        let pasta = Self.raiz.appendingPathComponent("Sources")
        let todos = try XCTUnwrap(FileManager.default.enumerator(at: pasta, includingPropertiesForKeys: nil))
        var saida: [(String, String)] = []
        for case let url as URL in todos where url.pathExtension == "swift" {
            for linha in try String(contentsOf: url, encoding: .utf8).components(separatedBy: "\n") {
                let limpa = linha.trimmingCharacters(in: .whitespaces)
                if limpa.isEmpty || limpa.hasPrefix("//") { continue }
                saida.append((url.lastPathComponent, limpa))
            }
        }
        XCTAssertFalse(saida.isEmpty)
        return saida
    }

    func testOTerminalSoAbreNoClique() throws {
        let chamadas = try linhasDeCodigo().filter {
            $0.texto.contains("abrirLogin()") && !$0.texto.contains("func abrirLogin()")
                && $0.arquivo != "LimitesContas.swift"
        }
        let semClique = chamadas.filter { !$0.texto.hasPrefix("Button") }
        XCTAssertEqual(semClique.map(\.texto), [], "erro não abre o Terminal")
        XCTAssertEqual(chamadas.map(\.arquivo).sorted(), ["PaginaBrainstorm.swift", "WizardNorte.swift"])
    }

    /// O efeito mora em `abrirLogin()`: vale para o Brainstorm e para o assistente do norte.
    func testAbrirLoginTrazOClaudeDeVoltaSobATrava() throws {
        let linhas = try linhasDeCodigo().filter { $0.arquivo == "PaginaBrainstorm.swift" }.map(\.texto)
        let inicio = try XCTUnwrap(linhas.firstIndex(of: "static func abrirLogin() {"))
        let corpo = Array(linhas[(inicio + 1)...].prefix { !$0.contains("static func ") })
        let marca = corpo.firstIndex(of: "presencaClaude.pedirLogin()")
        XCTAssertNotNil(marca, "o clique não desliga a marca")
        guard let marca else { return }
        XCTAssertEqual(corpo[..<marca].last, "trava.lock()")
        XCTAssertEqual(corpo[(marca + 1)...].first, "trava.unlock()")
        let abre = try XCTUnwrap(corpo.firstIndex { $0.contains("NSWorkspace.shared.open") })
        XCTAssertLessThan(marca, abre, "a marca sai antes de o Terminal abrir")
    }

    func testTelaEscreveIdeiaSemAcento() throws {
        // `BrainstormCLI` aceita a grafia antiga na resposta do modelo; não é texto de tela.
        let velhas = try linhasDeCodigo().filter {
            $0.arquivo != "BrainstormCLI.swift"
                && ($0.texto.lowercased().contains("idéia") || $0.texto.contains("caixa de baixo"))
        }
        XCTAssertEqual(velhas.map(\.texto), [])
        let catalogo = try String(contentsOf: Self.raiz.appendingPathComponent("Resources/Localizable.xcstrings"),
                                  encoding: .utf8).lowercased()
        XCTAssertFalse(catalogo.contains("idéia"))
        XCTAssertFalse(catalogo.contains("caixa de baixo"))
    }

    func testContagensTemSingularEPluralNosDoisIdiomas() throws {
        let dados = try Data(contentsOf: Self.raiz.appendingPathComponent("Resources/Localizable.xcstrings"))
        let catalogo = try XCTUnwrap(JSONSerialization.jsonObject(with: dados) as? [String: Any])
        let textos = try XCTUnwrap(catalogo["strings"] as? [String: Any])
        let chaves = [
            "%lld cards ainda não enviados serão substituídos, com as edições que você fez. Os já enviados não mudam.",
            "%lld cards marcados estão incompletos. Abra e complete o que falta.",
            "%lld histórias",
            "O quadro tem %lld histórias do repositório %@. Ao trocar para %@, ele é zerado para não mandar card ao repositório errado. O chat e a ideia ficam.",
        ]
        for chave in chaves {
            let locais = (textos[chave] as? [String: Any])?["localizations"] as? [String: Any]
            for idioma in ["pt-BR", "en"] {
                let variacoes = (locais?[idioma] as? [String: Any])?["variations"] as? [String: Any]
                let plural = variacoes?["plural"] as? [String: Any]
                XCTAssertEqual(plural.map { Set($0.keys) }, ["one", "other"], "\(idioma): \(chave)")
            }
        }
    }
}
