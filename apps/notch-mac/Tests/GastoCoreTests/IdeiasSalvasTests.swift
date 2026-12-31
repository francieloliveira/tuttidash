import XCTest
@testable import GastoCore

/// A ideia do Brainstorm no disco: formato, gravação, respostas e troca. Nada fora de `PastaTemp`.
final class IdeiasSalvasTests: XCTestCase {
    static let agora = Date(timeIntervalSince1970: 1_798_716_240)

    static func uuid(_ n: Int) -> UUID {
        UUID(uuidString: String(format: "aaaaaaaa-0000-4000-8000-%012d", n))!
    }

    static func card(_ n: Int, _ titulo: String = "Avisar a hora da rega", marcado: Bool = false) -> UserStory {
        UserStory(id: uuid(n), title: titulo, description: "Como morador, quero o aviso.",
                  acceptanceCriteria: ["o aviso toca às 8h"], priority: 2, estimate: 5, esforco: .medio,
                  lane: "claude", approved: marcado, objetivo: "Ninguém esquece a rega", norteServido: "§1",
                  prova: "AvisoTests", foraDeEscopo: ["clima"], arquivos: ["Aviso.swift"],
                  dependencias: ["nenhuma"])
    }

    /// Todos os campos do contrato preenchidos.
    static func completa(_ n: Int = 1, projeto: String = "p-horta") -> IdeiaBrainstorm {
        var i = IdeiaBrainstorm(id: uuid(n), contexto: .projeto(projeto), repositorio: "app", criadaEm: agora)
        i.alteradaEm = agora.addingTimeInterval(432.48)
        i.mensagens = [
            ChatMessage(id: uuid(101), isAgent: false, text: "Aviso de rega"),
            ChatMessage(id: uuid(102), isAgent: true, text: "Qual horário?", itens: ["às 8h", "às 18h"],
                        itensUsados: ["às 8h"]),
            ChatMessage(id: uuid(103), isAgent: false, text: "Smallest slice", original: "Menor fatia",
                        aguardando: true),
        ]
        i.ideia = "Avisar quem mora em apartamento\nna hora de regar."
        i.mensagensNaIdeia = 2
        i.itensNaIdeia = ["às 8h"]
        i.quadro.cards = [card(201), card(202, "Silenciar no domingo", marcado: true)]
        i.resumoDosCards = "Avisar na hora de regar."
        i.enviados = [
            EnvioSalvo(historiaID: uuid(203), titulo: "Cadastrar vaso", fase: .enviado, issueID: "issue-1",
                       identifier: "TST-12", url: "https://linear.example/TST-12"),
            EnvioSalvo(historiaID: uuid(201), titulo: "Avisar a hora da rega", fase: .incerto),
        ]
        return i
    }

    private func objeto(_ i: IdeiaBrainstorm) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: ArquivoIdeia.escrever(i)) as? [String: Any])
    }

    private func ler(_ o: [String: Any], pasta: UUID = uuid(1)) throws -> IdeiaBrainstorm {
        try ArquivoIdeia.ler(JSONSerialization.data(withJSONObject: o), pasta: pasta)
    }

    // MARK: - Formato

    func testVoltaIgual() throws {
        let i = Self.completa()
        XCTAssertEqual(try ArquivoIdeia.ler(ArquivoIdeia.escrever(i), pasta: i.id), i)
        // Milissegundos que o ponto flutuante arredonda para baixo não mudam na volta.
        for ms in 0..<1_000 {
            var j = i
            j.alteradaEm = ArquivoIdeia.emMilissegundos(Self.agora.addingTimeInterval(Double(ms) / 1_000))
            XCTAssertEqual(try ArquivoIdeia.ler(ArquivoIdeia.escrever(j), pasta: j.id).alteradaEm, j.alteradaEm)
        }
    }

    func testCamposDoContrato() throws {
        let o = try objeto(Self.completa())
        XCTAssertEqual(Set(o.keys), ["schema", "id", "titulo", "criadaEm", "alteradaEm", "contexto", "repositorio",
                                     "mensagens", "ideia", "mensagensNaIdeia", "itensNaIdeia", "historias",
                                     "resumoDosCards", "enviados"])
        XCTAssertEqual(o["schema"] as? Int, 1)
        XCTAssertEqual(o["id"] as? String, Self.uuid(1).uuidString)
        XCTAssertEqual(o["titulo"] as? String, "Aviso de rega")
        XCTAssertEqual(o["criadaEm"] as? String, "2026-12-31T11:24:00.000Z")
        XCTAssertEqual(o["alteradaEm"] as? String, "2026-12-31T11:31:12.480Z")
        XCTAssertEqual(o["contexto"] as? [String: String], ["tipo": "projeto", "id": "p-horta"])
        XCTAssertEqual(o["repositorio"] as? String, "app")
        XCTAssertEqual(o["mensagensNaIdeia"] as? Int, 2)
        XCTAssertEqual(o["itensNaIdeia"] as? [String], ["às 8h"])
        XCTAssertEqual(o["resumoDosCards"] as? String, "Avisar na hora de regar.")

        let mensagens = try XCTUnwrap(o["mensagens"] as? [NSDictionary])
        XCTAssertEqual(mensagens[1], ["id": Self.uuid(102).uuidString, "agente": true, "texto": "Qual horário?",
                                      "original": NSNull(), "itens": ["às 8h", "às 18h"], "itensUsados": ["às 8h"],
                                      "aguardando": false])
        XCTAssertEqual(mensagens[2]["original"] as? String, "Menor fatia")
        XCTAssertEqual(mensagens[2]["aguardando"] as? Bool, true)

        let historias = try XCTUnwrap(o["historias"] as? [NSDictionary])
        XCTAssertEqual(historias[0], [
            "id": Self.uuid(201).uuidString, "titulo": "Avisar a hora da rega",
            "descricao": "Como morador, quero o aviso.", "aceite": ["o aviso toca às 8h"], "prioridade": 2,
            "estimativa": 5, "esforco": "medio", "lane": "claude", "incluido": false,
            "objetivo": "Ninguém esquece a rega", "norteServido": "§1", "prova": "AvisoTests",
            "foraDeEscopo": ["clima"], "arquivos": ["Aviso.swift"], "dependencias": ["nenhuma"]])
        XCTAssertEqual(historias[1]["incluido"] as? Bool, true)

        let enviados = try XCTUnwrap(o["enviados"] as? [NSDictionary])
        XCTAssertEqual(enviados[0], ["historiaID": Self.uuid(203).uuidString, "titulo": "Cadastrar vaso",
                                     "fase": "enviado", "issueID": "issue-1", "identifier": "TST-12",
                                     "url": "https://linear.example/TST-12", "espera": [Any]()] as NSDictionary)
        XCTAssertEqual(enviados[1]["identifier"] as? NSNull, NSNull())
    }

    func testContextoNuncaVazio() throws {
        var i = Self.completa()
        for vazio in ["", "  "] {
            i.contexto = .projeto(vazio)
            XCTAssertThrowsError(try ArquivoIdeia.escrever(i))
        }
        i.contexto = .semProjeto
        XCTAssertEqual(try objeto(i)["contexto"] as? [String: String], ["tipo": "semProjeto"])
        XCTAssertEqual(try ArquivoIdeia.ler(ArquivoIdeia.escrever(i), pasta: i.id).contexto, .semProjeto)

        var o = try objeto(Self.completa())
        for ruim in [["tipo": "projeto", "id": ""], ["tipo": "projeto"], ["tipo": "outro"], [:]] {
            o["contexto"] = ruim
            XCTAssertThrowsError(try ler(o), "\(ruim)")
        }
    }

    func testCampoDesconhecidoSobrevive() throws {
        var o = try objeto(Self.completa())
        let criacao: NSDictionary = ["nome": "Horta", "querGitHub": true, "etapas": [["em": 1.5, "ref": NSNull()]]]
        o["criacao"] = criacao
        o["norteRascunho"] = "## 1. Objetivo"
        o["contador"] = 7
        var i = try ler(o)
        i.ideia = "outra"
        let volta = try objeto(i)
        XCTAssertEqual(volta["criacao"] as? NSDictionary, criacao)
        XCTAssertEqual(volta["norteRascunho"] as? String, "## 1. Objetivo")
        XCTAssertEqual(volta["contador"] as? Int, 7)
        XCTAssertEqual(volta["ideia"] as? String, "outra")
        // `true` continua booleano, não vira 1.
        let texto = String(decoding: try ArquivoIdeia.escrever(i), as: UTF8.self)
        XCTAssertTrue(texto.contains("\"querGitHub\":true"), texto)
    }

    func testRecusas() throws {
        let bom = try objeto(Self.completa())
        XCTAssertNoThrow(try ler(bom))

        func problema(_ dados: Data, pasta: UUID = Self.uuid(1)) -> ProblemaIdeia? {
            do { _ = try ArquivoIdeia.ler(dados, pasta: pasta); return nil } catch { return error as? ProblemaIdeia }
        }
        func trocando(_ chave: String, _ valor: Any?) throws -> ProblemaIdeia? {
            var o = bom
            o[chave] = valor
            return problema(try JSONSerialization.data(withJSONObject: o))
        }
        XCTAssertEqual(try trocando("schema", 2), .versaoMaior(2))
        for ruim in [nil, 0, "1", true, 1.5] as [Any?] { XCTAssertEqual(try trocando("schema", ruim), .ilegivel) }
        XCTAssertEqual(problema(Data("{\"schema\": 1".utf8)), .ilegivel)
        XCTAssertEqual(problema(Data()), .ilegivel)
        XCTAssertEqual(problema(Data("[]".utf8)), .ilegivel)
        XCTAssertEqual(problema(try ArquivoIdeia.escrever(Self.completa()), pasta: Self.uuid(2)), .ilegivel)

        // Versão maior vem antes de qualquer outra conferência: o resto pode ter mudado de forma.
        XCTAssertEqual(problema(Data("{\"schema\": 3, \"mensagens\": 9}".utf8)), .versaoMaior(3))

        for chave in ["id", "criadaEm", "alteradaEm", "contexto", "repositorio", "mensagens", "ideia",
                      "mensagensNaIdeia", "itensNaIdeia", "historias", "resumoDosCards", "enviados"] {
            XCTAssertEqual(try trocando(chave, nil), .ilegivel, "falta \(chave)")
            XCTAssertEqual(try trocando(chave, chave == "ideia" ? 5 : true), .ilegivel, "tipo de \(chave)")
        }
        XCTAssertEqual(try trocando("mensagensNaIdeia", -1), .ilegivel)
        XCTAssertEqual(try trocando("criadaEm", "ontem"), .ilegivel)

        func trocandoNoPrimeiro(_ lista: String, _ chave: String, _ valor: Any) throws -> ProblemaIdeia? {
            var itens = try XCTUnwrap(bom[lista] as? [[String: Any]])
            itens[0][chave] = valor
            return try trocando(lista, itens)
        }
        XCTAssertEqual(try trocandoNoPrimeiro("enviados", "fase", "voando"), .ilegivel)
        XCTAssertEqual(try trocandoNoPrimeiro("historias", "esforco", "enorme"), .ilegivel)
        XCTAssertEqual(try trocandoNoPrimeiro("historias", "incluido", 1), .ilegivel)
        XCTAssertEqual(try trocandoNoPrimeiro("historias", "prioridade", true), .ilegivel)
        XCTAssertEqual(try trocandoNoPrimeiro("mensagens", "aguardando", "sim"), .ilegivel)
        XCTAssertEqual(try trocandoNoPrimeiro("mensagens", "original", 3), .ilegivel)
    }

    func testTitulo() {
        var i = IdeiaBrainstorm(id: Self.uuid(1), contexto: .semProjeto, repositorio: "", criadaEm: Self.agora)
        XCTAssertEqual(i.titulo, "Ideia sem título")
        i.quadro.cards = [Self.card(201)]
        XCTAssertEqual(i.titulo, "Avisar a hora da rega")
        i.ideia = "\n  Resumo da horta  \nsegunda linha"
        XCTAssertEqual(i.titulo, "Resumo da horta")
        i.mensagens = [ChatMessage(isAgent: true, text: "Descreva"),
                       ChatMessage(isAgent: false, text: "Menor fatia", original: "Menor fatia")]
        XCTAssertEqual(i.titulo, "Resumo da horta", "botão pronto não é fala da pessoa")
        i.mensagens.append(ChatMessage(isAgent: false, text: "Quero um aviso\nde rega"))
        XCTAssertEqual(i.titulo, "Quero um aviso")
        i.mensagens = [ChatMessage(isAgent: false, text: String(repeating: "a", count: 90))]
        XCTAssertEqual(i.titulo.count, 60)
        XCTAssertTrue(i.titulo.hasSuffix("…"))
    }
}
