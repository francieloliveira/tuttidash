import XCTest
@testable import GastoCore

/// O envio card a card: nunca duplica e nunca chama de criado o que não provou. Linear falso.
@MainActor
final class EnvioDeCardsTests: XCTestCase {
    private typealias Bancada = IdeiasSalvasTests.Bancada
    private static func uuid(_ n: Int) -> UUID { IdeiasSalvasTests.uuid(n) }
    private let ids = [uuid(201), uuid(202), uuid(203)]

    /// Uma ideia com três cards marcados, já no disco.
    private func comTresCards(_ ideias: IdeiasSalvas) throws -> UUID {
        let id = try XCTUnwrap(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""))
        ideias.mudar(id) { i in
            i.ideia = "resumo"
            i.quadro.cards = [201, 202, 203].map { IdeiasSalvasTests.card($0, "card \($0)", marcado: true) }
        }
        try ideias.salvarAgora(id)
        return id
    }

    private func criado(_ n: Int) -> ResultadoEnvio {
        .criado(CardCriado(issueID: "issue-\(n)", identifier: "TST-\(n)", url: "https://linear.example/TST-\(n)"))
    }

    private func noDisco(_ b: Bancada, _ id: UUID) throws -> [String: String] {
        let o = try JSONSerialization.jsonObject(with: XCTUnwrap(b.bytes(id))) as? [String: Any]
        let enviados = try XCTUnwrap(o?["enviados"] as? [[String: Any]])
        return Dictionary(uniqueKeysWithValues: enviados.map { ($0["titulo"] as! String, $0["fase"] as! String) })
    }

    // MARK: Interrupção

    func testFecharNoMeioDoEnvioViraIncerto() async throws {
        let b = try Bancada()
        var primeira: IdeiasSalvas? = b.abrir()
        let id = try comTresCards(try XCTUnwrap(primeira))
        // O app fecha durante o segundo: o disco fica como estava naquela chamada.
        var retrato = Data()
        var chamadas = 0
        _ = await EnvioDeCards.enviar(ideia: id, cards: ids, em: try XCTUnwrap(primeira)) { _ in
            chamadas += 1
            if chamadas == 2 { retrato = b.bytes(id) ?? Data() }
            return self.criado(chamadas)
        }
        primeira = nil
        try retrato.write(to: b.arquivo(id))

        let ideias = b.abrir()
        let i = try XCTUnwrap(ideias.ideia(id))
        XCTAssertEqual(i.enviados.map(\.fase), [.enviado, .incerto])
        XCTAssertEqual(i.enviados[0].identifier, "TST-1")
        XCTAssertEqual(i.quadro.cards.map(\.id), [ids[1], ids[2]])
        XCTAssertEqual(i.quadro.cards.map(\.approved), [false, true])
        XCTAssertEqual(i.incertos.map(\.id), [ids[1]])
        XCTAssertEqual(b.bytes(id), retrato, "abrir não grava")
    }

    func testIncertoExigeEscolha() throws {
        var i = IdeiasSalvasTests.completa()
        i.enviados = []
        i.quadro.cards = [201, 202].map { IdeiasSalvasTests.card($0, marcado: true) }
        XCTAssertNotNil(i.comecarEnvio(ids[0]))
        XCTAssertNil(i.comecarEnvio(ids[0]), "já está a caminho")
        i.terminarEnvio(ids[0], .incerto("tempo esgotado"))

        XCTAssertFalse(i.podeMexer(ids[0]))
        XCTAssertTrue(i.podeMexer(ids[1]))
        i.marcar(ids[0], true)
        i.marcarTodas(true)
        XCTAssertEqual(i.quadro.cards.map(\.approved), [false, true])
        XCTAssertNil(i.comecarEnvio(ids[0]))
        XCTAssertFalse(i.removerCard(ids[0]))
        XCTAssertFalse(i.guardarCard(i.quadro.cards[0]))

        var liberado = i
        liberado.resolverIncerto(ids[0], jaEsta: false)
        XCTAssertEqual(liberado.enviados, [])
        XCTAssertEqual(liberado.quadro.cards.map(\.approved), [false, true], "enviar é outro clique")
        liberado.marcar(ids[0], true)
        XCTAssertNotNil(liberado.comecarEnvio(ids[0]))

        i.resolverIncerto(ids[0], jaEsta: true)
        XCTAssertEqual(i.enviados.map(\.fase), [.enviado])
        XCTAssertNil(i.enviados[0].identifier)
        XCTAssertEqual(i.quadro.cards.map(\.id), [ids[1]])
        i.resolverIncerto(ids[0], jaEsta: false)
        XCTAssertEqual(i.enviados.count, 1, "o que está enviado não volta a ser incerto")
    }

    // MARK: Registro antes do envio

    func testSemRegistroNaoEnvia() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        var chamadas = 0
        b.falha = IdeiasSalvasTests.SemEspaco()
        var r = await EnvioDeCards.enviar(ideia: id, cards: ids, em: ideias) { _ in
            chamadas += 1
            return self.criado(chamadas)
        }
        XCTAssertEqual(chamadas, 0)
        XCTAssertEqual(r.parou, "sem espaço")
        XCTAssertEqual(ideias.ideia(id)?.enviados, [])
        XCTAssertEqual(ideias.ideia(id)?.quadro.cards.count, 3)
        XCTAssertEqual(ideias.ideia(id)?.quadro.fase, .livre)

        b.falha = nil
        r = await EnvioDeCards.enviar(ideia: id, cards: ids, em: ideias) { _ in
            chamadas += 1
            b.falha = IdeiasSalvasTests.SemEspaco()
            return self.criado(chamadas)
        }
        XCTAssertEqual(chamadas, 1)
        XCTAssertEqual(r.criados.map(\.identifier), ["TST-1"])
        XCTAssertEqual(r.parou, "sem espaço")
        XCTAssertEqual(ideias.ideia(id)?.quadro.cards.count, 2)
    }

    func testCadaPassoEstaNoDisco() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        var vistos: [[String: String]] = []
        _ = await EnvioDeCards.enviar(ideia: id, cards: Array(ids.prefix(2)), em: ideias) { _ in
            vistos.append((try? self.noDisco(b, id)) ?? [:])
            return self.criado(vistos.count)
        }
        XCTAssertEqual(vistos, [["card 201": "enviando"], ["card 201": "enviado", "card 202": "enviando"]])
        XCTAssertEqual(try noDisco(b, id), ["card 201": "enviado", "card 202": "enviado"])
    }

    func testEnviaAVersaoAtualDoCard() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        var titulos: [String] = []
        _ = await EnvioDeCards.enviar(ideia: id, cards: ids, em: ideias) { card in
            titulos.append(card.title)
            if titulos.count == 1 {
                ideias.mudar(id) { i in
                    var segundo = i.quadro.cards[1]
                    segundo.title = "editado"
                    XCTAssertTrue(i.guardarCard(segundo))
                    i.marcar(self.ids[2], false)
                }
            }
            return self.criado(titulos.count)
        }
        XCTAssertEqual(titulos, ["card 201", "editado"], "o desmarcado no meio não vai")
    }

    func testFimDoEnvioComOutraIdeiaAberta() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        let outra = try XCTUnwrap(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""))
        ideias.mudar(outra) { $0.ideia = "outra" }
        ideias.salvarTudo()
        let antes = b.bytes(outra)
        let r = await EnvioDeCards.enviar(ideia: id, cards: [ids[0]], em: ideias) { _ in
            XCTAssertEqual(ideias.enviando, id)
            XCTAssertFalse(ideias.iniciarEnvio(outra), "um envio por vez no app")
            let segundo = await EnvioDeCards.enviar(ideia: outra, cards: [], em: ideias) { _ in self.criado(9) }
            XCTAssertNotNil(segundo.parou)
            return self.criado(1)
        }
        XCTAssertEqual(r.criados.count, 1)
        let enviado = try XCTUnwrap(ideias.ideia(id)?.enviados.first)
        XCTAssertEqual(enviado.identifier, "TST-1")
        XCTAssertEqual(enviado.url, "https://linear.example/TST-1")
        XCTAssertEqual(enviado.issueID, "issue-1")
        XCTAssertEqual(b.bytes(outra), antes)
        XCTAssertNil(ideias.enviando)
    }

    // MARK: Cada resposta

    func testClassificacaoDosErros() {
        for certo in ["proxy do Linear indisponível", "Linear: operação negada (criar_issue)",
                      "Linear HTTP 400: Argument Validation Error", "Linear HTTP 401: HTTP 401",
                      "Linear HTTP 429: rate limited"] {
            guard case .naoCriado(let motivo) = ResultadoEnvio.de(erro: certo) else {
                XCTFail("devia ser não criado: \(certo)")
                continue
            }
            XCTAssertEqual(motivo, certo)
        }
        for duvidoso in ["timed out", "Linear: rede indisponível", "Linear HTTP 500: HTTP 500",
                         "Linear HTTP 503: x", "Linear HTTP 408: HTTP 408", "Linear: erro", "Linear: resposta inválida",
                         "Linear: resposta sem data", "proxy do Linear respondeu mal",
                         "resposta do proxy sem data", "falha no proxy", "", "qualquer outra coisa",
                         "Traceback… Linear HTTP 400: x", "Linear HTTP 4: x"] {
            guard case .incerto = ResultadoEnvio.de(erro: duvidoso) else {
                XCTFail("devia ser incerto: \(duvidoso)")
                continue
            }
        }
    }

    func testCriadoExigeProva() {
        func de(_ corpo: Any?) -> ResultadoEnvio {
            ResultadoEnvio.de(resposta: corpo.map { ["issueCreate": $0] } ?? [:])
        }
        let card: [String: Any] = ["id": "issue-1", "identifier": "TST-1", "url": "https://linear.example/TST-1"]
        XCTAssertEqual(de(["success": true, "issue": card]), criado(1))
        XCTAssertEqual(de(["success": true, "issue": ["id": "issue-1", "identifier": "TST-1"]]),
                       .criado(CardCriado(issueID: "issue-1", identifier: "TST-1", url: nil)))
        let semProva: [Any?] = [
            nil, NSNull(), [String: Any](), ["issue": card], ["success": NSNull(), "issue": card], ["success": true],
            ["success": true, "issue": NSNull()], ["success": true, "issue": ["identifier": "TST-1"]],
            ["success": true, "issue": ["id": "issue-1", "identifier": " "]],
            ["success": true, "issue": ["id": "", "identifier": "TST-1"]],
        ]
        for corpo in semProva {
            guard case .incerto = de(corpo) else {
                XCTFail("devia ser incerto: \(String(describing: corpo))")
                continue
            }
        }
        guard case .naoCriado = de(["success": false]) else { return XCTFail("success false não criou") }
    }

    func testNaoCriadoMantemOCardMarcado() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        let r = await EnvioDeCards.enviar(ideia: id, cards: ids, em: ideias) { card in
            switch card.title {
            case "card 201": return .naoCriado("proxy do Linear indisponível")
            case "card 202": return .incerto("timed out")
            default: return self.criado(3)
            }
        }
        XCTAssertEqual(r.naoCriados, [.init(titulo: "card 201", motivo: "proxy do Linear indisponível")])
        XCTAssertEqual(r.incertos, [.init(titulo: "card 202", motivo: "timed out")])
        XCTAssertEqual(r.criados.map(\.identifier), ["TST-3"])
        XCTAssertNil(r.parou)
        let i = try XCTUnwrap(ideias.ideia(id))
        XCTAssertEqual(i.quadro.cards.map(\.approved), [true, false])
        XCTAssertEqual(i.enviados.map(\.fase), [.incerto, .enviado])
        XCTAssertEqual(try noDisco(b, id), ["card 202": "incerto", "card 203": "enviado"])
    }

    // MARK: O que o envio trava

    func testTrocarRepositorioDuranteOEnvioTrava() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        _ = await EnvioDeCards.enviar(ideia: id, cards: [ids[0]], em: ideias) { _ in
            XCTAssertEqual(ideias.mudar(id) { $0.trocarRepositorio("app") }, false)
            let i = ideias.ideia(id)
            XCTAssertEqual(i?.repositorio, "")
            XCTAssertEqual(i?.quadro.cards.count, 3)
            XCTAssertNotNil(TravaBrainstorm.trocarRepositorio(fase: i?.quadro.fase ?? .livre, incertos: 0))
            return self.criado(1)
        }
        XCTAssertNil(TravaBrainstorm.trocarRepositorio(fase: .livre, incertos: 0))
        XCTAssertEqual(ideias.mudar(id) { $0.trocarRepositorio("app") }, true)
        XCTAssertEqual(ideias.ideia(id)?.enviados.count, 1, "o que já foi continua registrado")
    }

    /// Folha de edição aberta antes do envio e salva depois: seria um segundo card no Linear.
    func testSalvarCardJaEnviadoNaoORecria() async throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try comTresCards(ideias)
        var naFolha = try XCTUnwrap(ideias.ideia(id)?.quadro.cards[0])
        naFolha.title = "editado na folha"
        _ = await EnvioDeCards.enviar(ideia: id, cards: [ids[0]], em: ideias) { _ in
            XCTAssertEqual(ideias.mudar(id) { $0.guardarCard(naFolha) }, false, "a caminho")
            XCTAssertEqual(ideias.mudar(id) { $0.removerCard(naFolha.id) }, false)
            return self.criado(1)
        }
        XCTAssertEqual(ideias.mudar(id) { $0.guardarCard(naFolha) }, false)
        XCTAssertEqual(ideias.ideia(id)?.quadro.cards.map(\.title), ["card 202", "card 203"])
        // Card novo e card ainda no quadro continuam salvando.
        XCTAssertEqual(ideias.mudar(id) { $0.guardarCard(IdeiasSalvasTests.card(209, "novo")) }, true)
        XCTAssertEqual(ideias.ideia(id)?.quadro.cards.map(\.title), ["novo", "card 202", "card 203"])
    }

    /// A folha guarda o id da ideia em que abriu: outra aberta depois não recebe o card.
    func testFolhaDoCardMexeNaIdeiaEmQueAbriu() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let a = try comTresCards(ideias)
        var naFolha = try XCTUnwrap(ideias.ideia(a)?.quadro.cards[0])
        naFolha.title = "editado na folha"
        let outra = try XCTUnwrap(ideias.nova(contexto: .projeto("p-feira"), repositorio: ""))
        ideias.mudar(outra) { $0.ideia = "outra ideia" }
        let antes = ideias.ideia(outra)
        XCTAssertEqual(ideias.mudar(a) { $0.guardarCard(naFolha) }, true)
        XCTAssertEqual(ideias.mudar(a) { $0.removerCard(self.ids[1]) }, true)
        XCTAssertEqual(ideias.mudar(a) { $0.guardarCard(IdeiasSalvasTests.card(209, "novo")) }, true)
        XCTAssertEqual(ideias.ideia(a)?.quadro.cards.map(\.title), ["novo", "editado na folha", "card 203"])
        XCTAssertEqual(ideias.ideia(outra), antes)

        try ideias.apagar(a)
        XCTAssertNil(ideias.mudar(a) { $0.guardarCard(naFolha) })
        XCTAssertNil(ideias.mudar(a) { $0.removerCard(naFolha.id) })
        ideias.salvarTudo()
        XCTAssertNil(ideias.ideia(a))
        XCTAssertNil(b.bytes(a), "apagada não volta ao disco")
        XCTAssertEqual(ideias.ideia(outra)?.quadro.cards, [])
    }

    func testTravasComIncerto() {
        let gerar = TravaBrainstorm.gerarHistorias(ideia: "x", reescrevendo: false, fase: .livre, incertos: 1)
        let trocar = TravaBrainstorm.trocarRepositorio(fase: .livre, incertos: 1)
        XCTAssertNotNil(gerar)
        XCTAssertNotNil(trocar)
        XCTAssertNotEqual(gerar, trocar)
        XCTAssertEqual(TravaBrainstorm.cartaoIdeia(ideia: "x", temNovidade: true, reescrevendo: false,
                                                   respondendo: false, fase: .livre, incertos: 1), gerar)
        XCTAssertNotNil(TravaBrainstorm.aprovar(marcados: 1, incompletos: 0, fase: .livre, outraEnviando: true))

        var i = IdeiasSalvasTests.completa()
        XCTAssertEqual(i.incertos.count, 1)
        XCTAssertNil(i.pedirGeracao(confirmado: true))
        XCTAssertFalse(i.trocarRepositorio("outro"))
        XCTAssertEqual(i.quadro.cards.count, 2)

        // Contexto e trava do arquivo: cada um com o seu motivo, em toda ação de agente, card e envio.
        let bases = [
            TravaBrainstorm.base(bloqueio: nil, contexto: .semProjeto),
            TravaBrainstorm.base(bloqueio: nil, contexto: .foraDoCadastro),
            TravaBrainstorm.base(bloqueio: nil, contexto: .semRepositorio("app")),
            TravaBrainstorm.base(bloqueio: "outra cópia", contexto: .pronto(ContextoBrainstorm(projeto: nil))),
        ]
        XCTAssertEqual(Set(bases.compactMap { $0 }).count, 4)
        XCTAssertNil(TravaBrainstorm.base(bloqueio: nil, contexto: .pronto(ContextoBrainstorm(projeto: nil))))
        for base in bases {
            XCTAssertEqual(TravaBrainstorm.enviarMensagem(texto: "oi", respondendo: false, base: base), base)
            XCTAssertEqual(TravaBrainstorm.gerarIdeia(temNovidade: true, reescrevendo: false, respondendo: false,
                                                      base: base), base)
            XCTAssertEqual(TravaBrainstorm.gerarHistorias(ideia: "x", reescrevendo: false, fase: .livre, base: base),
                           base)
            XCTAssertEqual(TravaBrainstorm.cartaoIdeia(ideia: "", temNovidade: true, reescrevendo: false,
                                                       respondendo: false, fase: .livre, base: base), base)
            XCTAssertEqual(TravaBrainstorm.mexerNosCards(fase: .livre, base: base), base)
            XCTAssertEqual(TravaBrainstorm.aprovar(marcados: 1, incompletos: 0, fase: .livre, base: base), base)
        }
    }
}
