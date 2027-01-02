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
        XCTAssertEqual(chamadas.map(\.arquivo).sorted(), ["PaginaBrainstorm.swift", "PaginaBrainstorm.swift", "WizardNorte.swift"])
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

    /// Conversas salvas: cada texto novo existe em português e em inglês, e o que saiu da tela
    /// saiu do catálogo.
    func testTextosDaFatiaNosDoisIdiomas() throws {
        let dados = try Data(contentsOf: Self.raiz.appendingPathComponent("Resources/Localizable.xcstrings"))
        let catalogo = try XCTUnwrap(JSONSerialization.jsonObject(with: dados) as? [String: Any])
        let textos = try XCTUnwrap(catalogo["strings"] as? [String: Any])
        func local(_ chave: String, _ idioma: String) -> [String: Any]? {
            ((textos[chave] as? [String: Any])?["localizations"] as? [String: Any])?[idioma] as? [String: Any]
        }
        func valor(_ no: Any?) -> String? {
            ((no as? [String: Any])?["stringUnit"] as? [String: Any])?["value"] as? String
        }
        let chaves = [
            "A ideia não foi apagada",
            "Apagar",
            "Apagar esta ideia?",
            "Apagar ideia…",
            "As ideias ficam salvas só neste Mac. O texto vai para o provedor do modelo, e o CLI do agente guarda a própria cópia da conversa.",
            "Confira no Linear antes de enviar de novo.",
            "A mudança não foi salva: ela foi apagada enquanto o card estava aberto.",
            "Ele foi enviado, ou pode ter sido, enquanto estava aberto. A mudança não foi salva.",
            "Entendi",
            "Enviar de novo",
            "Esta ideia não tem projeto. Você pode ler, editar o resumo e apagar.",
            "Esta ideia não existe mais",
            "Este card já foi ao Linear",
            "Fora do cadastro",
            "Há card que pode já estar no Linear. Resolva antes de gerar de novo.",
            "Há card que pode já estar no Linear. Resolva antes de trocar de repositório.",
            "Ideia sem título",
            "Ideias salvas neste Mac: abrir outra, começar uma nova ou apagar esta.",
            "Já está lá",
            "Já no Linear, e continuam lá:",
            "Mostrar no Finder",
            "Nova ideia",
            "Não está, liberar",
            "Não foi possível abrir a pasta das ideias: %@",
            "Não salvo: %@",
            "O Linear não confirmou os cards",
            "O Linear não criou o card",
            "O Linear respondeu sem confirmar o card",
            "O card volta ao normal, desmarcado. Enviar é outro clique.",
            "O envio parou antes do fim: %@",
            "O projeto desta ideia saiu do cadastro. Você pode ler, editar o resumo e apagar.",
            "O repositório %@ saiu do projeto. Escolha outro para continuar.",
            "Outra cópia do TuttiDash está com as ideias abertas",
            "Outra ideia está enviando cards ao Linear. Espere terminar.",
            "Pode já estar no Linear",
            "Podem já estar no Linear:",
            "Repositório deste contexto: a pasta que o agente lê e a etiqueta repo:<slug> do card. Sem escolha, vale o principal.",
            "Sem projeto",
            "Sem resposta",
            "Tira o card daqui. Ele já existe no Linear.",
            "card sem número",
            "e mais %lld",
            "já existe uma ideia com este número",
            "não há espaço no disco",
            "o card ficou incompleto",
            "sem permissão para gravar na pasta das ideias",
            "«%@» vai para a Lixeira, com a conversa, o resumo e os cards.",
        ]
        for chave in chaves {
            XCTAssertEqual(valor(local(chave, "pt-BR")), chave)
            let ingles = valor(local(chave, "en")) ?? ""
            XCTAssertFalse(ingles.isEmpty, "sem inglês: \(chave)")
            XCTAssertNotEqual(ingles, chave)
        }
        for chave in ["%lld ideias não puderam ser abertas", "%lld histórias"] {
            for idioma in ["pt-BR", "en"] {
                let plural = (local(chave, idioma)?["variations"] as? [String: Any])?["plural"] as? [String: Any]
                let um = valor(plural?["one"]), varios = valor(plural?["other"])
                XCTAssertNotNil(um, "\(idioma): \(chave)")
                XCTAssertNotNil(varios, "\(idioma): \(chave)")
                XCTAssertNotEqual(um, varios)
            }
        }
        // O que o app mostra vem do código: chave que ninguém usa seria texto esquecido.
        let fonte = try linhasDeCodigo().map(\.texto).joined(separator: "\n")
        for chave in chaves {
            let trecho = chave.components(separatedBy: "%").map { $0.drop { $0 == "@" || $0 == "l" || $0 == "d" } }
                .max { $0.count < $1.count } ?? ""
            XCTAssertTrue(fonte.contains(trecho), "sem uso: \(chave)")
        }
        for saiu in ["Limpar tudo", "o chat", "a ideia", "o que está nesta tela"] {
            XCTAssertNil(textos[saiu], "ficou no catálogo: \(saiu)")
        }
        XCTAssertFalse(textos.keys.contains { $0.hasPrefix("Pertence a ") })
    }
}
