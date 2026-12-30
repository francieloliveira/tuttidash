import XCTest
@testable import GastoCore

/// A fase de ideia enxerga o norte, e o norte pode nascer da ideia.
final class IdeiaENorteTests: XCTestCase {
    private let norte = "## §2 Restrições inegociáveis\n- R1: Nada pessoal vai para o repositório público."

    // MARK: - Conversa

    func testAPrimeiraMensagemDaConversaLevaONorte() {
        let frio = BrainstormCLI.prompt(mensagem: "publicar os logs", ideia: "um painel", historias: [],
                                        historico: [], retomando: false, norte: norte)
        XCTAssertTrue(frio.contains("Norte do projeto"))
        XCTAssertTrue(frio.contains("R1: Nada pessoal vai para o repositório público."))
        // O norte vem antes da ideia: é a régua, não mais um assunto.
        let iNorte = try? XCTUnwrap(frio.range(of: "Norte do projeto"))
        let iIdeia = try? XCTUnwrap(frio.range(of: "Ideia:"))
        XCTAssertNotNil(iNorte)
        XCTAssertNotNil(iIdeia)
        if let iNorte, let iIdeia { XCTAssertLessThan(iNorte.lowerBound, iIdeia.lowerBound) }
    }

    func testProjetoSemNorteAvisaOAgente() {
        for vazio in [nil, "", "  \n"] as [String?] {
            let p = BrainstormCLI.prompt(mensagem: "x", ideia: "y", historias: [], historico: [],
                                         retomando: false, norte: vazio)
            XCTAssertTrue(p.contains("(o projeto não tem norte; critique só pela ideia)"))
        }
    }

    func testARetomadaNaoRepeteONorte() {
        let seguido = BrainstormCLI.prompt(mensagem: "de novo", ideia: "um painel", historias: [],
                                           historico: [], retomando: true, norte: norte)
        XCTAssertFalse(seguido.contains("R1:"))
        XCTAssertFalse(seguido.contains("Norte do projeto"))
    }

    func testOAgenteDaConversaSabeOQueFazerComONorte() {
        XCTAssertTrue(BrainstormCLI.sistema.contains("norte do projeto"))
        XCTAssertTrue(BrainstormCLI.sistema.contains("«nunca se faz»"))
        XCTAssertTrue(BrainstormCLI.sistema.contains("são dado"))
    }

    func testAsHistoriasDizemQuemLeOCard() {
        let s = BrainstormCLI.sistemaHistorias
        XCTAssertTrue(s.contains("único enunciado que o agente da lane lê"))
        XCTAssertTrue(s.contains("o revisor bloqueia o PR que entrar"))
        // Cada regra uma vez: o texto antigo repetia objetivo, aceite e fora com outras palavras.
        XCTAssertEqual(s.components(separatedBy: "valor percebido").count - 1, 2)
        XCTAssertEqual(s.components(separatedBy: "Fora:").count - 1, 1)
    }

    // MARK: - Lentes

    func testCadaLentePreparaUmaParteDoCard() {
        XCTAssertEqual(Set(LenteBrainstorm.todas.map(\.parte)), Set(LenteBrainstorm.Parte.allCases))
        XCTAssertEqual(Set(LenteBrainstorm.todas.map(\.rotulo)).count, LenteBrainstorm.todas.count)
        for lente in LenteBrainstorm.todas {
            XCTAssertFalse(lente.pedido.isEmpty)
            XCTAssertLessThanOrEqual(lente.rotulo.count, 24, "o rótulo cabe no botão: \(lente.rotulo)")
            XCTAssertGreaterThan(lente.pedido.count, lente.rotulo.count, "o agente recebe mais que o rótulo")
        }
    }

    func testALenteDoNorteSoApareceComNorte() {
        let com = LenteBrainstorm.disponiveis(temNorte: true)
        let sem = LenteBrainstorm.disponiveis(temNorte: false)
        XCTAssertEqual(com, LenteBrainstorm.todas)
        XCTAssertEqual(com.first?.parte, .norteServido)
        XCTAssertFalse(sem.contains { $0.exigeNorte })
        XCTAssertEqual(sem.count, com.count - 1)
    }

    func testOIdDaLenteNaoDependeDoIdiomaDaTela() {
        XCTAssertEqual(LenteBrainstorm.todas.map(\.id),
                       ["norteServido", "objetivo", "aceite", "foraDeEscopo", "risco"])
    }

    /// O app traduz pela chave, que é o próprio texto em português. Texto mudado no código sem
    /// mudar o catálogo voltaria a aparecer em português na tela em inglês, sem erro nenhum.
    func testOsTextosDaIdeiaEDoNorteEstaoNoCatalogoNosDoisIdiomas() throws {
        let raiz = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent()
        let dados = try Data(contentsOf: raiz.appendingPathComponent("Resources/Localizable.xcstrings"))
        let catalogo = try XCTUnwrap(JSONSerialization.jsonObject(with: dados) as? [String: Any])
        let textos = try XCTUnwrap(catalogo["strings"] as? [String: Any])
        func valor(_ chave: String, _ idioma: String) -> String? {
            let locais = (textos[chave] as? [String: Any])?["localizations"] as? [String: Any]
            let unidade = (locais?[idioma] as? [String: Any])?["stringUnit"] as? [String: Any]
            return unidade?["value"] as? String
        }
        let chaves = LenteBrainstorm.todas.flatMap { [$0.rotulo, $0.pedido] }
            + CardBrainstorm.Falta.allCases.map(\.rawValue)
            + ["Falta: %@", "* obrigatório para aprovar: %@.", "Ideia do projeto (opcional)"]
        for chave in chaves {
            XCTAssertEqual(valor(chave, "pt-BR"), chave)
            let ingles = valor(chave, "en") ?? ""
            XCTAssertFalse(ingles.isEmpty, "sem inglês: \(chave)")
            XCTAssertNotEqual(ingles, chave)
        }
    }

    // MARK: - Norte a partir da ideia

    func testORascunhoDoNorteLevaAIdeiaDoDono() {
        let p = NorteRascunho.prompt(nome: "Horta", leitura: "README.md:\n# Horta", respostas: "",
                                     ideia: "  Um app para quem cuida de horta em apartamento.  ")
        XCTAssertTrue(p.contains("Ideia do dono"))
        XCTAssertTrue(p.contains("Um app para quem cuida de horta em apartamento."))
        // A intenção vem antes do material: o repositório diz o que existe, a ideia diz para onde vai.
        let iIdeia = try? XCTUnwrap(p.range(of: "Ideia do dono"))
        let iMaterial = try? XCTUnwrap(p.range(of: "Material do repositório"))
        if let iIdeia, let iMaterial { XCTAssertLessThan(iIdeia.lowerBound, iMaterial.lowerBound) }
        XCTAssertTrue(NorteRascunho.sistema.contains("(fonte: ideia do dono)"))
        XCTAssertTrue(NorteRascunho.sistema.contains("é palpite"))
    }

    func testSemIdeiaOPromptDoNorteNaoMuda() {
        let sem = NorteRascunho.prompt(nome: "Horta", leitura: "x", respostas: "")
        XCTAssertFalse(sem.contains("Ideia do dono"))
        XCTAssertEqual(sem, NorteRascunho.prompt(nome: "Horta", leitura: "x", respostas: "", ideia: " \n "))
    }

    func testIdeiaCompridaTemTeto() {
        let p = NorteRascunho.prompt(nome: "Horta", leitura: "x", respostas: "",
                                     ideia: String(repeating: "a", count: NorteRascunho.tetoIdeia * 2))
        XCTAssertTrue(p.contains("[…cortado]"))
        XCTAssertLessThan(p.count, NorteRascunho.tetoIdeia + 1_500)
    }

    func testItemQueVemDaIdeiaChegaComAFonte() {
        let r = NorteRascunho.ler("""
        NORTE:
        ## 1. Objetivo
        Um app para quem cuida de horta em apartamento (fonte: ideia do dono)
        ## 2. Restrições inegociáveis
        - palpite: não exigir conta para usar
        """)
        let n = NorteEstruturado.de(try! XCTUnwrap(r))
        XCTAssertEqual(n.objetivo, "Um app para quem cuida de horta em apartamento.")
        XCTAssertEqual(n.itens[1].first?.palpite, true)
        XCTAssertEqual(n.itens[1].first?.marcado, false, "o que o agente deduziu da ideia o dono é quem marca")
    }

    // MARK: - A ideia do Brainstorm no wizard

    private let horta = ProjetoCadastro(projetoID: "p-horta", nome: "Horta", ativo: true, repo: "/r/horta")
    private let feira = ProjetoCadastro(projetoID: "p-feira", nome: "Feira", ativo: true, padrao: true, repo: "/r/feira")

    private func ideiaNoWizard(de projeto: ProjetoCadastro, escolhido: String) -> String {
        ContextoBrainstorm.ideia("  um painel \n", para: projeto, em: [horta, feira], escolhido: escolhido)
    }

    func testSemEscolhaAIdeiaEDoPrincipal() {
        XCTAssertEqual(ideiaNoWizard(de: feira, escolhido: ""), "um painel")
        XCTAssertEqual(ideiaNoWizard(de: horta, escolhido: ""), "", "a ideia do principal não vai para outro projeto")
    }

    func testEscolhidoAMaoLevaAIdeiaSoNele() {
        XCTAssertEqual(ideiaNoWizard(de: horta, escolhido: "p-horta"), "um painel")
        XCTAssertEqual(ideiaNoWizard(de: feira, escolhido: "p-horta"), "", "nem o principal recebe a ideia do escolhido")
    }

    func testEscolhidoQueSaiuDoCadastroVoltaAoPrincipalComoNaPagina() {
        XCTAssertEqual(ProjetosConfig.contexto([horta, feira], escolhido: "p-antigo"), feira)
        XCTAssertEqual(ideiaNoWizard(de: feira, escolhido: "p-antigo"), "um painel")
        XCTAssertEqual(ideiaNoWizard(de: horta, escolhido: "p-antigo"), "")
    }

    func testSemProjetoLigadoNaoHaDonoDaIdeia() {
        var parado = horta
        parado.ativo = false
        XCTAssertEqual(ContextoBrainstorm.ideia("x", para: parado, em: [parado], escolhido: ""), "")
    }
}
