import XCTest
@testable import GastoCore

/// Versões dos CLIs na tela de Ferramentas: o app só lê o arquivo do verificador e traduz códigos.
final class VersoesCLITests: XCTestCase {
    private let fuso = TimeZone(identifier: "America/Sao_Paulo")!

    /// Uma entrada como o verificador grava, com um ou mais campos trocados.
    private func ler(_ troca: [String: Any] = [:], schema: Any = 1) throws -> VersaoCLI {
        let pasta = try PastaTemp()
        var e: [String: Any] = ["origem": "homebrew", "instalada": "2.0.29", "disponivel": "2.5.1",
                                "disponivel_em": "2026-12-31T11:24:00Z", "tentado_em": "2026-12-31T11:24:00Z",
                                "situacao": "ha_versao_nova", "motivo": ""]
        e.merge(troca) { $1 }
        let dados = try JSONSerialization.data(withJSONObject: ["schema": schema, "clis": ["x": e]])
        try dados.write(to: pasta.url.appendingPathComponent(VersoesCLI.arquivo))
        return VersoesCLI.ler(pasta: pasta.url)["x"] ?? .semDado
    }

    func testLeOEstadoGravadoPeloPython() {
        let v = VersoesCLI.ler(pasta: Fixtures.estado)
        XCTAssertEqual(Set(v.keys), ["claude", "codex", "opencode", "grok", "dsh"])
        XCTAssertEqual(v["opencode"]?.linha(fuso: fuso),
                       "Homebrew · instalada 2.0.29 · disponível 2.5.1 · dado de 31/12 08:24")
        XCTAssertEqual(v["opencode"]?.textoSituacao, "Há versão nova")
        XCTAssertEqual(v["claude"]?.textoSituacao, "Em dia")
        XCTAssertEqual(v["grok"]?.textoSituacao, "Atrasado: rode grok update no Terminal")
        XCTAssertEqual(v["codex"]?.linha(fuso: fuso), "npm · instalada 0.180.0 · disponível: sem dado")
        XCTAssertEqual(v["codex"]?.textoSituacao, "Sem dado")
        XCTAssertEqual(v["dsh"]?.textoSituacao, "Só aviso: instalação que o TuttiDash não reconhece")
        XCTAssertEqual(Set(v.filter(\.value.pedeAtencao).keys), ["opencode", "grok"])
    }

    func testTextoDeCadaSituacao() throws {
        let casos: [([String: Any], String, Bool)] = [
            (["situacao": "em_dia"], "Em dia", false),
            ([:], "Há versão nova", true),
            (["origem": "npm"], "Há versão nova", true),
            (["origem": "claude", "situacao": "atrasado"], "Atrasado: rode claude update no Terminal", true),
            (["origem": "grok", "situacao": "atrasado"], "Atrasado: rode grok update no Terminal", true),
            (["origem": "app", "situacao": "atrasado"], "Atrasado: atualize pelo app", true),
            (["origem": "outra", "situacao": "so_aviso", "motivo": "origem"],
             "Só aviso: instalação que o TuttiDash não reconhece", false),
            (["origem": "outra", "situacao": "so_aviso", "motivo": "tap"],
             "Só aviso: fórmula de outro repositório do Homebrew", false),
            (["situacao": "sem_dado"], "Sem dado", false)]
        for (troca, texto, atencao) in casos {
            let v = try ler(troca)
            XCTAssertEqual(v.textoSituacao, texto)
            XCTAssertEqual(v.pedeAtencao, atencao, texto)
        }
        // Sem rede e sem dado anterior, ou resposta fora do formato.
        let semDisponivel = try ler(["disponivel": NSNull(), "disponivel_em": NSNull(), "situacao": "sem_dado"])
        XCTAssertEqual(semDisponivel.linha(fuso: fuso), "Homebrew · instalada 2.0.29 · disponível: sem dado")
        XCTAssertEqual(semDisponivel.textoSituacao, "Sem dado")
        // Versão instalada ilegível.
        let semInstalada = try ler(["origem": "app", "instalada": NSNull(), "situacao": "sem_dado"])
        XCTAssertEqual(semInstalada.linha(fuso: fuso),
                       "App · instalada: sem dado · disponível 2.5.1 · dado de 31/12 08:24")
        XCTAssertEqual(semInstalada.textoSituacao, "Sem dado")
        // A data segue o fuso de quem olha.
        XCTAssertTrue(try ler().linha(fuso: TimeZone(secondsFromGMT: 0)!).hasSuffix("dado de 31/12 11:24"))
    }

    func testClaudeMostraCanalEstavel() throws {
        let v = try ler(["origem": "claude", "instalada": "2.1.358", "disponivel": "2.1.352", "situacao": "em_dia"])
        XCTAssertEqual(v.linha(fuso: fuso),
                       "Instalador próprio · instalada 2.1.358 · canal estável 2.1.352 · dado de 31/12 08:24")
        XCTAssertEqual(v.textoSituacao, "Em dia")
    }

    func testArquivoAusenteOuEstranhoViraSemDado() throws {
        let vazia = try PastaTemp()
        XCTAssertTrue(VersoesCLI.ler(pasta: vazia.url).isEmpty)
        for texto in ["", "{ quebrado", "[]", #"{"schema": 1}"#, #"{"schema": 1, "clis": []}"#,
                      #"{"schema": 1, "clis": {"x": "y"}}"# + String(repeating: " ", count: 1 << 20)] {
            try vazia.escrever(VersoesCLI.arquivo, texto)
            XCTAssertTrue(VersoesCLI.ler(pasta: vazia.url).isEmpty, String(texto.prefix(30)))
        }
        try vazia.escrever(VersoesCLI.arquivo, #"{"schema": 1, "clis": {"x": "y"}}"#)
        XCTAssertEqual(VersoesCLI.ler(pasta: vazia.url)["x"], .semDado)
        XCTAssertEqual(VersaoCLI.semDado.linha(fuso: fuso), "instalada: sem dado · disponível: sem dado")
        XCTAssertEqual(VersaoCLI.semDado.textoSituacao, "Sem dado")
        XCTAssertFalse(VersaoCLI.semDado.pedeAtencao)

        XCTAssertEqual(try ler(schema: 2), .semDado)
        XCTAssertEqual(try ler(schema: true), .semDado)
        // O arquivo é gravável por uma lane: nada fora do formato chega à tela.
        for troca: [String: Any] in [
            ["origem": "rode isto"], ["situacao": "clique aqui"], ["situacao": 1], ["motivo": "texto livre"],
            ["instalada": "2.0.29 rode isto"], ["instalada": "2.0.29\n"], ["instalada": "٢.٠.٢٩"], ["instalada": 2],
            ["disponivel": "latest"], ["disponivel_em": "ontem"], ["disponivel_em": NSNull()],
            ["disponivel_em": "2026-13-40T00:00:00Z"], ["disponivel_em": "2026-12-31T11:24:00Z x"],
            ["disponivel": NSNull()]] {
            XCTAssertEqual(try ler(troca), .semDado, "\(troca)")
        }
    }

    /// Código conhecido em combinação que o verificador nunca grava também não vira afirmação.
    func testCombinacaoSemSentidoViraSemDado() throws {
        for troca: [String: Any] in [
            ["situacao": "atrasado"], ["origem": "grok"], ["origem": "outra", "situacao": "em_dia"],
            ["situacao": "so_aviso", "motivo": "tap"], ["origem": "outra", "situacao": "so_aviso"],
            ["instalada": NSNull(), "situacao": "em_dia"],
            ["disponivel": NSNull(), "disponivel_em": NSNull()]] {
            let v = try ler(troca)
            XCTAssertEqual(v.textoSituacao, "Sem dado", "\(troca)")
            XCTAssertFalse(v.pedeAtencao, "\(troca)")
        }
    }

    func testArquivoQueNaoEComumNaoPrendeOApp() throws {
        let pasta = try PastaTemp()
        XCTAssertEqual(mkfifo(pasta.url.appendingPathComponent(VersoesCLI.arquivo).path, 0o600), 0)
        XCTAssertTrue(VersoesCLI.ler(pasta: pasta.url).isEmpty)
    }

    /// O app traduz pela chave, que é o próprio texto em português (igual a `IdeiaENorteTests`).
    func testTextosNoCatalogoNosDoisIdiomas() throws {
        let url = Fixtures.raizRepo.appendingPathComponent("apps/notch-mac/Resources/Localizable.xcstrings")
        let catalogo = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let textos = try XCTUnwrap(catalogo["strings"] as? [String: Any])
        func valor(_ chave: String, _ idioma: String) -> String? {
            let locais = (textos[chave] as? [String: Any])?["localizations"] as? [String: Any]
            let unidade = (locais?[idioma] as? [String: Any])?["stringUnit"] as? [String: Any]
            return unidade?["value"] as? String
        }
        let chaves = ["Em dia", "Há versão nova", "Sem dado", "Atrasado: rode %@ no Terminal",
                      "Atrasado: atualize pelo app", "Só aviso: instalação que o TuttiDash não reconhece",
                      "Só aviso: fórmula de outro repositório do Homebrew",
                      "Instalador próprio", "Outra origem", "instalada %@", "instalada: sem dado",
                      "disponível %@", "disponível: sem dado", "canal estável %@", "dado de %@",
                      "Consultando versões…",
                      "Não consegui consultar todas as versões agora. Nas que falharam, vale o último dado, com a data.",
                      "O verificador de versões não está no app ou foi recusado. Reinstale o TuttiDash.",
                      "A consulta de versões falhou. Vale o último dado gravado.",
                      "As versões são conferidas a cada 6 horas com a operação ligada, ou quando você clica em Conferir de novo."]
        for chave in chaves {
            XCTAssertEqual(valor(chave, "pt-BR"), chave)
            let ingles = valor(chave, "en") ?? ""
            XCTAssertFalse(ingles.isEmpty, "sem inglês: \(chave)")
            XCTAssertNotEqual(ingles, chave)
        }
    }
}
