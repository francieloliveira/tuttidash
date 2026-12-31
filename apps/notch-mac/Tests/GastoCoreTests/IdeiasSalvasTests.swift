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

    // MARK: - Gravação

    /// Uma pasta de ideias com relógio, agendador e Lixeira falsos.
    final class Bancada {
        let temp: PastaTemp
        let pasta: URL
        var agora = IdeiasSalvasTests.agora
        var agendados: [(atraso: TimeInterval, tarefa: () -> Void)] = []
        var gravacoes = 0
        /// Lançado no lugar da gravação.
        var falha: Error?
        var lixo: [URL] = []
        var falhaDaLixeira: Error?

        init() throws {
            temp = try PastaTemp()
            pasta = temp.url.appendingPathComponent("ideias")
        }

        func abrir() -> IdeiasSalvas {
            IdeiasSalvas(
                pasta: pasta, relogio: { [unowned self] in agora },
                agendar: { [unowned self] in agendados.append(($0, $1)) },
                lixeira: { [unowned self] url in
                    if let falhaDaLixeira { throw falhaDaLixeira }
                    let destino = temp.url.appendingPathComponent("lixeira")
                    try FileManager.default.createDirectory(at: destino, withIntermediateDirectories: true)
                    try FileManager.default.moveItem(at: url, to: destino.appendingPathComponent(url.lastPathComponent))
                    lixo.append(url)
                },
                gravar: { [unowned self] dados, url, primeira in
                    if let falha { throw falha }
                    try IdeiasSalvas.gravarNoDisco(dados, url, primeira)
                    gravacoes += 1
                })
        }

        func dispararAgendados() {
            let tarefas = agendados
            agendados = []
            tarefas.forEach { $0.tarefa() }
        }

        func arquivo(_ id: UUID) -> URL {
            pasta.appendingPathComponent(id.uuidString).appendingPathComponent("ideia.json")
        }

        func bytes(_ id: UUID) -> Data? { try? Data(contentsOf: arquivo(id)) }

        func plantar(_ i: IdeiaBrainstorm) throws { try plantar(ArquivoIdeia.escrever(i), i.id) }

        func plantar(_ dados: Data, _ id: UUID) throws {
            try FileManager.default.createDirectory(at: arquivo(id).deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try dados.write(to: arquivo(id))
        }

        /// Todos os arquivos das ideias, menos a trava.
        func foto() -> [String: Data] {
            var f: [String: Data] = [:]
            for case let u as URL in FileManager.default.enumerator(at: pasta, includingPropertiesForKeys: nil)! {
                if u.lastPathComponent == ".trava" { continue }
                f[u.path] = (try? Data(contentsOf: u)) ?? Data()
            }
            return f
        }

        func permissao(_ url: URL) throws -> Int {
            try XCTUnwrap(FileManager.default.attributesOfItem(atPath: url.path)[.posixPermissions] as? Int)
        }
    }

    struct SemEspaco: LocalizedError { var errorDescription: String? { "sem espaço" } }

    @discardableResult
    private func escrita(_ ideias: IdeiasSalvas, _ texto: String, projeto: String = "p-horta") throws -> UUID {
        let id = try XCTUnwrap(ideias.nova(contexto: .projeto(projeto), repositorio: ""))
        ideias.mudar(id) { $0.ideia = texto }
        return id
    }

    func testFecharEAbrirVoltaIgual() throws {
        let b = try Bancada()
        var primeira: IdeiasSalvas? = b.abrir()
        XCTAssertNil(primeira?.bloqueio)
        let id = try XCTUnwrap(primeira?.nova(contexto: .projeto("p-horta"), repositorio: "app"))
        let modelo = Self.completa()
        b.agora = b.agora.addingTimeInterval(61.2345)
        primeira?.mudar(id) {
            $0.mensagens = modelo.mensagens
            $0.ideia = modelo.ideia
            $0.mensagensNaIdeia = 2
            $0.itensNaIdeia = modelo.itensNaIdeia
            $0.quadro.cards = modelo.quadro.cards
            $0.resumoDosCards = modelo.resumoDosCards
            $0.enviados = modelo.enviados
        }
        primeira?.salvarTudo()
        let antes = try XCTUnwrap(primeira?.ideia(id))
        primeira = nil

        let segunda = b.abrir()
        XCTAssertNil(segunda.bloqueio)
        XCTAssertEqual(segunda.ideia(id), antes)
        XCTAssertEqual(segunda.lista(projeto: "p-horta"), [id])
        XCTAssertEqual(segunda.lista(projeto: "p-feira"), [])
    }

    func testPermissoes() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try escrita(ideias, "um")
        for texto in ["dois", "três"] {
            ideias.mudar(id) { $0.ideia = texto }
            try ideias.salvarAgora(id)
            XCTAssertEqual(try b.permissao(b.pasta), 0o700)
            XCTAssertEqual(try b.permissao(b.arquivo(id).deletingLastPathComponent()), 0o700)
            XCTAssertEqual(try b.permissao(b.arquivo(id)), 0o600)
        }
        XCTAssertEqual(try b.permissao(b.pasta.appendingPathComponent(".trava")), 0o600)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: b.arquivo(id).deletingLastPathComponent().path),
                       ["ideia.json"], "não sobra temporário")
    }

    func testIlegivelOuMaiorFicaComOsMesmosBytes() throws {
        let b = try Bancada()
        try b.plantar(Data("{quebrado".utf8), Self.uuid(7))
        try b.plantar(Data("{\"schema\": 9}".utf8), Self.uuid(8))
        try b.plantar(Self.completa(1))
        let ideias = b.abrir()
        XCTAssertEqual(ideias.problemas, [Self.uuid(7): .ilegivel, Self.uuid(8): .versaoMaior(9)])
        XCTAssertEqual(ideias.lista(projeto: "p-horta"), [Self.uuid(1)])
        ideias.mudar(Self.uuid(1)) { $0.ideia = "mudou" }
        XCTAssertNil(ideias.mudar(Self.uuid(7)) { $0.ideia = "x" })
        ideias.salvarTudo()
        XCTAssertEqual(b.bytes(Self.uuid(7)), Data("{quebrado".utf8))
        XCTAssertEqual(b.bytes(Self.uuid(8)), Data("{\"schema\": 9}".utf8))
        XCTAssertNotEqual(b.bytes(Self.uuid(1)), try ArquivoIdeia.escrever(Self.completa(1)))
    }

    func testUmaGravacaoPorIntervalo() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try XCTUnwrap(ideias.nova(contexto: .semProjeto, repositorio: ""))
        for n in 1...10 { ideias.mudar(id) { $0.ideia = "texto \(n)" } }
        XCTAssertEqual(b.agendados.map(\.atraso), [0.5], "mudar de novo não adia a gravação")
        XCTAssertEqual(b.gravacoes, 0)
        b.dispararAgendados()
        XCTAssertEqual(b.gravacoes, 1)
        XCTAssertEqual(try ArquivoIdeia.ler(XCTUnwrap(b.bytes(id)), pasta: id).ideia, "texto 10")
        ideias.mudar(id) { $0.ideia = "depois" }
        XCTAssertEqual(b.agendados.count, 1, "a mudança seguinte agenda outra vez")
        ideias.salvarTudo()
        b.dispararAgendados()
        XCTAssertEqual(b.gravacoes, 2, "o que já foi gravado não grava de novo")
    }

    func testAbrirNaoGrava() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let antes = b.foto()
        let ideias = b.abrir()
        b.agora = b.agora.addingTimeInterval(3_600)
        _ = ideias.lista(projeto: "p-horta")
        ideias.mudar(Self.uuid(1)) { $0.ideia = $0.ideia }
        ideias.mudar(Self.uuid(1)) { $0.status = "só na tela" }
        ideias.salvarTudo()
        XCTAssertEqual(b.foto(), antes)
        XCTAssertTrue(b.agendados.isEmpty)
        XCTAssertEqual(ideias.ideia(Self.uuid(1))?.alteradaEm, Self.completa(1).alteradaEm)
    }

    func testEmBrancoNaoViraArquivo() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try XCTUnwrap(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""))
        XCTAssertEqual(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""), id)
        ideias.mudar(id) { $0.ideia = " \n" }
        try ideias.salvarAgora(id)
        ideias.salvarTudo()
        XCTAssertEqual(b.foto(), [:])
        XCTAssertTrue(ideias.soNaMemoria(id))
        XCTAssertEqual(ideias.lista(projeto: "p-horta"), [])
        XCTAssertNil(ideias.nova(contexto: .projeto(""), repositorio: ""))
        ideias.mudar(id) { $0.ideia = "um aviso" }
        XCTAssertNotEqual(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""), id)
        XCTAssertEqual(ideias.lista(projeto: "p-horta"), [id])
        // Depois de salva, esvaziar não a esconde: o arquivo existe e dá para apagar.
        ideias.salvarTudo()
        ideias.mudar(id) { $0.ideia = "" }
        XCTAssertFalse(ideias.soNaMemoria(id))
        XCTAssertEqual(ideias.lista(projeto: "p-horta"), [id])
    }

    func testFalhaMantemArquivoEMemoria() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try escrita(ideias, "guardado")
        ideias.salvarTudo()
        let antes = b.foto()
        b.falha = SemEspaco()
        ideias.mudar(id) { $0.ideia = "na memória" }
        b.dispararAgendados()
        XCTAssertEqual(b.foto(), antes)
        XCTAssertEqual(ideias.falhas, [id: "sem espaço"])
        XCTAssertEqual(ideias.ideia(id)?.ideia, "na memória")
        XCTAssertThrowsError(try ideias.salvarAgora(id))
        ideias.mudar(id) { $0.ideia = "de novo" }
        XCTAssertEqual(b.agendados.count, 1, "a mudança seguinte tenta outra vez")
        b.falha = nil
        b.dispararAgendados()
        XCTAssertEqual(ideias.falhas, [:])
        XCTAssertEqual(try ArquivoIdeia.ler(XCTUnwrap(b.bytes(id)), pasta: id).ideia, "de novo")
    }

    /// Sem escrita na pasta de verdade: o motivo é para gente, e o arquivo fica.
    func testPastaSemEscritaDizOMotivo() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try escrita(ideias, "guardado")
        ideias.salvarTudo()
        let antes = b.bytes(id)
        let pasta = b.arquivo(id).deletingLastPathComponent().path
        let nova = try escrita(ideias, "outra")
        XCTAssertEqual(chmod(b.pasta.path, 0o500), 0)
        defer { chmod(b.pasta.path, 0o700) }
        XCTAssertThrowsError(try ideias.salvarAgora(nova))
        XCTAssertEqual(ideias.falhas[nova], "sem permissão para gravar na pasta das ideias")
        XCTAssertTrue(FileManager.default.fileExists(atPath: pasta))
        XCTAssertEqual(b.bytes(id), antes)
    }

    func testTemporarioDeixadoNaoAtrapalha() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let tmp = b.arquivo(Self.uuid(1)).appendingPathExtension("tmp")
        try Data("{\"schema\": 1, \"id".utf8).write(to: tmp)
        let ideias = b.abrir()
        XCTAssertEqual(ideias.ideia(Self.uuid(1)), Self.completa(1))
        XCTAssertEqual(ideias.problemas, [:])
        ideias.mudar(Self.uuid(1)) { $0.ideia = "nova" }
        try ideias.salvarAgora(Self.uuid(1))
        XCTAssertEqual(try ArquivoIdeia.ler(XCTUnwrap(b.bytes(Self.uuid(1))), pasta: Self.uuid(1)).ideia, "nova")
        XCTAssertFalse(FileManager.default.fileExists(atPath: tmp.path))
    }

    func testAtalhoNoTemporarioNaoESeguido() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let alvo = try b.temp.escrever("alvo.txt", "intocado")
        try FileManager.default.createSymbolicLink(at: b.arquivo(Self.uuid(1)).appendingPathExtension("tmp"),
                                                   withDestinationURL: alvo)
        let ideias = b.abrir()
        ideias.mudar(Self.uuid(1)) { $0.ideia = "nova" }
        try ideias.salvarAgora(Self.uuid(1))
        XCTAssertEqual(try String(contentsOf: alvo, encoding: .utf8), "intocado")
        XCTAssertEqual(try ArquivoIdeia.ler(XCTUnwrap(b.bytes(Self.uuid(1))), pasta: Self.uuid(1)).ideia, "nova")
    }

    func testSegundaInstanciaFicaBloqueada() throws {
        let b = try Bancada()
        var primeira: IdeiasSalvas? = b.abrir()
        let id = try escrita(try XCTUnwrap(primeira), "da primeira")
        primeira?.salvarTudo()
        let antes = b.foto()

        let segunda = b.abrir()
        XCTAssertEqual(segunda.bloqueio, "Outra cópia do TuttiDash está com as ideias abertas")
        XCTAssertFalse(segunda.tentarTrava())
        XCTAssertEqual(segunda.lista(projeto: "p-horta"), [])
        XCTAssertNil(segunda.nova(contexto: .semProjeto, repositorio: ""))
        XCTAssertNil(segunda.mudar(id) { $0.ideia = "invasão" })
        XCTAssertThrowsError(try segunda.salvarAgora(id))
        segunda.salvarTudo()
        XCTAssertEqual(b.foto(), antes)
        XCTAssertTrue(b.agendados.count == 1, "só o agendamento da primeira")

        primeira = nil
        XCTAssertTrue(segunda.tentarTrava())
        XCTAssertNil(segunda.bloqueio)
        XCTAssertEqual(segunda.lista(projeto: "p-horta"), [id])
        XCTAssertEqual(b.foto(), antes)
        XCTAssertTrue(segunda.tentarTrava(), "com a trava na mão, não relê")
    }

    func testPastaQueNaoAbreBloqueiaComOMotivo() throws {
        let b = try Bancada()
        try b.temp.escrever("ideias", "um arquivo no lugar da pasta")
        let ideias = b.abrir()
        XCTAssertNotNil(ideias.bloqueio)
        XCTAssertNotEqual(ideias.bloqueio, "Outra cópia do TuttiDash está com as ideias abertas")
        XCTAssertNil(ideias.nova(contexto: .semProjeto, repositorio: ""))
        try FileManager.default.removeItem(at: b.pasta)
        XCTAssertTrue(ideias.tentarTrava())
        XCTAssertNil(ideias.bloqueio)
    }

    func testPrimeiraGravacaoNaoSobrescreve() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try escrita(ideias, "minha")
        try b.plantar(Data("de outro".utf8), id)
        XCTAssertThrowsError(try ideias.salvarAgora(id))
        XCTAssertEqual(b.bytes(id), Data("de outro".utf8))
        XCTAssertNotNil(ideias.falhas[id])
    }

    func testAberturaCom200Ideias() throws {
        let b = try Bancada()
        let fala = String(repeating: "Avisar quem mora em apartamento na hora de regar. ", count: 20)
        for n in 1...200 {
            var i = Self.completa(n)
            i.mensagens = (0..<48).map { ChatMessage(isAgent: $0 % 2 == 1, text: "\($0) " + fala) }
            try b.plantar(i)
        }
        let tamanho = try XCTUnwrap(b.bytes(Self.uuid(1))).count
        XCTAssertGreaterThan(tamanho, 50_000)
        let inicio = ContinuousClock.now
        let ideias = b.abrir()
        let tempo = ContinuousClock.now - inicio
        XCTAssertEqual(ideias.lista(projeto: "p-horta").count, 200)
        print("ABERTURA 200 ideias de \(tamanho) bytes: \(tempo)")
    }

    // MARK: - Resposta na ideia certa

    func testRespostaAtrasadaEntraNaIdeiaDeOrigem() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let origem = try escrita(ideias, "origem"), outra = try escrita(ideias, "outra")
        let pergunta = try XCTUnwrap(ideias.mudar(origem) { $0.perguntar("cabe?", original: nil) } ?? nil)
        XCTAssertNil(ideias.mudar(origem) { $0.perguntar("e agora?", original: nil) } ?? nil, "uma por ideia")
        ideias.salvarTudo()
        let bytesDaOutra = b.bytes(outra)
        XCTAssertNotNil(ideias.mudar(outra) { $0.perguntar("ao mesmo tempo", original: nil) } ?? nil)
        ideias.mudar(origem) { $0.responder(pergunta, texto: "cabe", itens: ["às 8h"]) }
        try ideias.salvarAgora(origem)

        let i = try XCTUnwrap(ideias.ideia(origem))
        XCTAssertEqual(i.mensagens.map(\.text), ["cabe?", "cabe"])
        XCTAssertEqual(i.mensagens.map(\.aguardando), [false, false])
        XCTAssertEqual(i.mensagens[1].itens, ["às 8h"])
        XCTAssertFalse(i.respondendo)
        XCTAssertEqual(b.bytes(outra), bytesDaOutra)
        XCTAssertEqual(ideias.ideia(outra)?.respondendo, true)
        // A mesma resposta de novo não entra duas vezes.
        ideias.mudar(origem) { $0.responder(pergunta, texto: "cabe", itens: []) }
        XCTAssertEqual(ideias.ideia(origem)?.mensagens.count, 2)
    }

    func testResumoAtrasadoSoTrocaOQueNaoMudou() throws {
        var i = Self.completa()
        i.reescrevendo = true
        XCTAssertEqual(i.receberIdeia(" novo \n", base: i.ideia, ate: 3, itens: ["às 18h"]), .trocada)
        XCTAssertFalse(i.reescrevendo)
        XCTAssertEqual(i.ideia, "novo")
        XCTAssertEqual(i.mensagensNaIdeia, 3)
        XCTAssertEqual(i.itensNaIdeia, ["às 8h", "às 18h"])
        XCTAssertEqual(i.receberIdeia("tarde", base: "o de antes", ate: 9, itens: ["x"]), .editadaNoMeio)
        XCTAssertEqual(i.receberIdeia(" ", base: "novo", ate: 9, itens: ["x"]), .vazia)
        XCTAssertEqual(i.ideia, "novo")
        XCTAssertEqual(i.mensagensNaIdeia, 3)
    }

    func testCardsAtrasadosEntramNaOrigem() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let a = try escrita(ideias, "resumo A"), c = try escrita(ideias, "resumo C")
        let pedidoA = try XCTUnwrap(ideias.mudar(a) { $0.pedirGeracao() } ?? nil)
        let pedidoC = try XCTUnwrap(ideias.mudar(c) { $0.pedirGeracao() } ?? nil)
        ideias.mudar(a) { $0.ideia = "resumo A editado depois do pedido" }
        XCTAssertEqual(ideias.mudar(c) { $0.receberCards(pedidoC, [Self.card(301, "de C")], resumo: "resumo C") },
                       .substituidos(1))
        XCTAssertEqual(ideias.mudar(a) { $0.receberCards(pedidoA, [Self.card(302, "de A")], resumo: "resumo A") },
                       .substituidos(1))
        XCTAssertEqual(ideias.ideia(a)?.quadro.cards.map(\.title), ["de A"])
        XCTAssertEqual(ideias.ideia(a)?.resumoDosCards, "resumo A")
        XCTAssertEqual(ideias.ideia(c)?.quadro.cards.map(\.title), ["de C"])
        XCTAssertEqual(ideias.ideia(c)?.resumoDosCards, "resumo C")

        // Falha mantém os cards e o resumo que os gerou.
        let outro = try XCTUnwrap(ideias.mudar(a) { $0.pedirGeracao(confirmado: true) } ?? nil)
        XCTAssertEqual(ideias.mudar(a) { $0.receberCards(outro, nil, resumo: "outro") }, .mantidos)
        XCTAssertEqual(ideias.ideia(a)?.resumoDosCards, "resumo A")
    }

    func testTrocarDeRepositorioAindaDescarta() throws {
        var i = IdeiaBrainstorm(id: Self.uuid(1), contexto: .projeto("p-horta"), repositorio: "", criadaEm: Self.agora)
        i.ideia = "resumo"
        let pedido = try XCTUnwrap(i.pedirGeracao())
        XCTAssertTrue(i.trocarRepositorio("app"))
        XCTAssertEqual(i.receberCards(pedido, [Self.card(301)], resumo: "resumo"), .descartada)
        XCTAssertEqual(i.repositorio, "app")
        XCTAssertEqual(i.quadro.cards, [])
        XCTAssertEqual(i.resumoDosCards, "")
        XCTAssertEqual(i.ideia, "resumo", "a conversa e o resumo ficam")
        XCTAssertEqual(i.quadro.fase, .livre)
    }

    func testRespostaParaIdeiaApagadaNaoRecria() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let sumiu = try escrita(ideias, "vai sumir")
        ideias.mudar(sumiu) { _ = $0.perguntar("cabe?", original: nil) }
        ideias.salvarTudo()
        try ideias.apagar(sumiu)
        b.agendados = []
        XCTAssertNil(ideias.mudar(sumiu) { $0.responder(Self.uuid(101), texto: "tarde", itens: []) })
        XCTAssertNil(ideias.mudar(sumiu) { $0.receberCards(1, [Self.card(301)], resumo: "") })
        ideias.salvarTudo()
        XCTAssertNil(ideias.ideia(sumiu))
        XCTAssertEqual(b.foto(), [:])
        XCTAssertTrue(b.agendados.isEmpty)
    }

    func testPerguntaInterrompida() throws {
        let b = try Bancada()
        var primeira: IdeiasSalvas? = b.abrir()
        let id = try escrita(try XCTUnwrap(primeira), "resumo")
        primeira?.mudar(id) { _ = $0.perguntar("cabe?", original: nil) }
        let noAr = try XCTUnwrap(primeira?.ideia(id))
        XCTAssertFalse(noAr.semResposta(noAr.mensagens[0]), "ainda no ar")
        primeira?.salvarTudo()
        primeira = nil

        let ideias = b.abrir()
        let i = try XCTUnwrap(ideias.ideia(id))
        let pergunta = i.mensagens[0]
        XCTAssertTrue(i.semResposta(pergunta))
        XCTAssertFalse(i.respondendo)
        XCTAssertTrue(i.podeReenviar(pergunta))
        XCTAssertEqual(ideias.mudar(id) { $0.reperguntar(pergunta.id) }, true)
        XCTAssertEqual(ideias.mudar(id) { $0.reperguntar(pergunta.id) }, false, "já está no ar")
        XCTAssertEqual(ideias.ideia(id)?.mensagens.count, 1)
        ideias.mudar(id) { $0.responder(pergunta.id, texto: "cabe", itens: []) }
        XCTAssertEqual(ideias.ideia(id)?.mensagens.map(\.text), ["cabe?", "cabe"])

        // Só a última pergunta pode ser reenviada.
        var j = i
        _ = j.perguntar("outra", original: nil)
        XCTAssertTrue(j.semResposta(pergunta))
        XCTAssertFalse(j.podeReenviar(pergunta))
        XCTAssertFalse(j.reperguntar(pergunta.id))
    }

    func testReenviarBotaoProntoMandaOPedidoInteiro() throws {
        let lente = LenteBrainstorm.todas[1]
        var i = IdeiaBrainstorm(id: Self.uuid(1), contexto: .projeto("p"), repositorio: "", criadaEm: Self.agora)
        _ = i.perguntar("Smallest slice", original: lente.rotulo)
        XCTAssertEqual(i.mensagens[0].pedidoAoAgente, lente.pedido)
        XCTAssertEqual(i.mensagens[0].paraAgente, lente.rotulo, "no histórico continua o rótulo")
        XCTAssertEqual(ChatMessage(isAgent: false, text: lente.rotulo).pedidoAoAgente, lente.rotulo,
                       "digitado à mão não é botão")
    }

    // MARK: - Sessão do agente

    func testSessaoPorIdeiaEPapel() {
        var s = SessoesAgente()
        let a = Self.uuid(1), c = Self.uuid(2)
        let papeis: [BrainstormCLI.Papel] = [.conversa, .reescrita, .historias]
        for (n, papel) in papeis.enumerated() {
            s.lembrar(ideia: a, papel: papel, pasta: "/r/horta", cli: "claude", sessao: "aaaaaaaa-\(n)")
            XCTAssertNil(s.ler(ideia: c, papel: papel, pasta: "/r/horta"))
            s.lembrar(ideia: c, papel: papel, pasta: "/r/horta", cli: "opencode", sessao: "ses_\(n)")
        }
        for (n, papel) in papeis.enumerated() {
            XCTAssertEqual(s.ler(ideia: a, papel: papel, pasta: "/r/horta")?.sessao, "aaaaaaaa-\(n)")
            XCTAssertEqual(s.ler(ideia: c, papel: papel, pasta: "/r/horta")?.sessao, "ses_\(n)")
            XCTAssertNil(s.ler(ideia: a, papel: papel, pasta: "/r/outra"), "outra pasta não retoma")
        }
        s.lembrar(ideia: a, papel: .norte, pasta: "/r/horta", cli: "claude", sessao: "aaaaaaaa-9")
        XCTAssertNil(s.ler(ideia: a, papel: .norte, pasta: "/r/horta"), "o norte não retoma")

        s.esquecerClaude()
        for papel in papeis {
            XCTAssertNil(s.ler(ideia: a, papel: papel, pasta: "/r/horta"))
            XCTAssertEqual(s.ler(ideia: c, papel: papel, pasta: "/r/horta")?.cli, "opencode")
        }
        s.esquecer(ideia: c)
        for papel in papeis { XCTAssertNil(s.ler(ideia: c, papel: papel, pasta: "/r/horta")) }
    }

    func testSessaoNaoVaiParaOArquivo() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try escrita(ideias, "resumo")
        var s = SessoesAgente()
        s.lembrar(ideia: id, papel: .conversa, pasta: "/r/horta", cli: "claude", sessao: "aaaaaaaa-segredo")
        ideias.salvarTudo()
        let texto = String(decoding: try XCTUnwrap(b.bytes(id)), as: UTF8.self)
        XCTAssertFalse(texto.contains("aaaaaaaa-segredo"))
        XCTAssertFalse(texto.lowercased().contains("sess"))
        XCTAssertNil(SessoesAgente().ler(ideia: id, papel: .conversa, pasta: "/r/horta"))
    }

    // MARK: - Contexto e troca

    private let app = RepositorioCadastro(slug: "app", repo: "/r/horta-app")
    private let site = RepositorioCadastro(slug: "site", repo: "/r/horta-site")
    private var horta: ProjetoCadastro {
        var p = ProjetoCadastro(projetoID: "p-horta", nome: "Horta", ativo: true, repo: "/r/horta")
        p.repos = [app, site]
        return p
    }
    private let feira = ProjetoCadastro(projetoID: "p-feira", nome: "Feira", ativo: true, padrao: true, repo: "/r/feira")

    func testTrocarEVoltarNaoPerdeNada() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let a = try XCTUnwrap(ideias.abrir(projeto: "p-horta"))
        let modelo = Self.completa()
        ideias.mudar(a) {
            $0.mensagens = modelo.mensagens
            $0.ideia = modelo.ideia
            $0.quadro.cards = modelo.quadro.cards
            $0.rascunho = "digitado e não enviado"
        }
        let antes = ideias.ideia(a)
        let outra = try XCTUnwrap(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""))
        XCTAssertNotEqual(outra, a)
        let daFeira = try XCTUnwrap(ideias.abrir(projeto: "p-feira"))
        ideias.mudar(daFeira) { $0.ideia = "barraca" }
        XCTAssertEqual(ideias.abrir(projeto: "p-horta"), a)
        XCTAssertEqual(ideias.ideia(a), antes)
    }

    func testAbrirProjetoTrazAUltimaIdeia() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let velha = try escrita(ideias, "velha")
        b.agora = b.agora.addingTimeInterval(60)
        let recente = try escrita(ideias, "recente")
        XCTAssertEqual(ideias.lista(projeto: "p-horta"), [recente, velha])
        XCTAssertEqual(ideias.abrir(projeto: "p-horta"), recente)
        b.agora = b.agora.addingTimeInterval(60)
        ideias.mudar(velha) { $0.ideia = "mexida agora" }
        XCTAssertEqual(ideias.abrir(projeto: "p-horta"), velha)

        let vazia = try XCTUnwrap(ideias.abrir(projeto: "p-feira"))
        XCTAssertEqual(ideias.ideia(vazia)?.emBranco, true)
        XCTAssertEqual(ideias.ideia(vazia)?.contexto, .projeto("p-feira"))
        XCTAssertEqual(ideias.abrir(projeto: "p-feira"), vazia, "abrir de novo não cria outra")
        XCTAssertNil(ideias.abrir(projeto: ""))
    }

    func testProjetoForaDoCadastroNaoViraPrincipal() throws {
        XCTAssertEqual(ContextoBrainstorm.resolver(.projeto("p-antigo"), repositorio: "", em: [horta, feira]),
                       .foraDoCadastro)
        XCTAssertEqual(ContextoBrainstorm.resolver(.semProjeto, repositorio: "", em: [horta, feira]), .semProjeto)
        XCTAssertEqual(ContextoBrainstorm.resolver(.projeto("p-horta"), repositorio: "", em: [horta, feira]),
                       .pronto(ContextoBrainstorm(projeto: horta)))
        var parado = horta
        parado.ativo = false
        XCTAssertEqual(ContextoBrainstorm.resolver(.projeto("p-horta"), repositorio: "", em: [parado]),
                       .pronto(ContextoBrainstorm(projeto: parado)), "parado continua no cadastro")

        // No assistente do norte: a ideia só vai para o projeto dela.
        var i = Self.completa(1, projeto: "p-antigo")
        i.ideia = "  um painel \n"
        XCTAssertEqual(ContextoBrainstorm.ideia(i, para: feira), "")
        XCTAssertEqual(ContextoBrainstorm.ideia(i, para: horta), "")
        i.contexto = .semProjeto
        XCTAssertEqual(ContextoBrainstorm.ideia(i, para: feira), "")
        i.contexto = .projeto("p-horta")
        XCTAssertEqual(ContextoBrainstorm.ideia(i, para: horta), "um painel")
        XCTAssertEqual(ContextoBrainstorm.ideia(i, para: feira), "")

        // A ideia continua à vista, em «Fora do cadastro».
        let b = try Bancada()
        try b.plantar(Self.completa(1, projeto: "p-antigo"))
        let ideias = b.abrir()
        XCTAssertEqual(ideias.foraDoCadastro([horta, feira]), [Self.uuid(1)])
        XCTAssertEqual(ideias.lista(projeto: "p-feira"), [])
    }

    func testRepositorioAusenteNaoViraPrincipal() {
        XCTAssertEqual(ContextoBrainstorm.resolver(.projeto("p-horta"), repositorio: "app", em: [horta]),
                       .pronto(ContextoBrainstorm(projeto: horta, repositorio: app)))
        var semApp = horta
        semApp.repos = [site]
        XCTAssertEqual(ContextoBrainstorm.resolver(.projeto("p-horta"), repositorio: "app", em: [semApp]),
                       .semRepositorio("app"))
        semApp.repos = []
        XCTAssertEqual(ContextoBrainstorm.resolver(.projeto("p-horta"), repositorio: "app", em: [semApp]),
                       .semRepositorio("app"))
    }

    func testSemProjetoContinuaVisivelDepoisDoCadastro() throws {
        let b = try Bancada()
        var primeira: IdeiasSalvas? = b.abrir()
        let id = try XCTUnwrap(primeira?.abrirInicial(escolhido: "", repositorio: "", projetos: []))
        primeira?.mudar(id) { $0.ideia = "escrita antes do cadastro" }
        primeira?.salvarTudo()
        let bytes = b.bytes(id)
        primeira = nil

        let ideias = b.abrir()
        let aberta = try XCTUnwrap(ideias.abrirInicial(escolhido: "", repositorio: "", projetos: [horta, feira]))
        XCTAssertNotEqual(aberta, id)
        XCTAssertEqual(ideias.ideia(aberta)?.contexto, .projeto("p-feira"))
        XCTAssertEqual(ideias.semProjeto, [id])
        XCTAssertFalse(ideias.adotarPrincipal(id, projetos: [horta, feira]))
        XCTAssertEqual(ideias.ideia(id)?.contexto, .semProjeto)
        XCTAssertEqual(ideias.ideia(id)?.ideia, "escrita antes do cadastro")
        XCTAssertEqual(b.bytes(id), bytes)
    }

    func testAbrirInicialVaiAoUltimoProjetoEscolhido() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try XCTUnwrap(ideias.abrirInicial(escolhido: "p-horta", repositorio: "app", projetos: [horta, feira]))
        XCTAssertEqual(ideias.ideia(id)?.contexto, .projeto("p-horta"))
        XCTAssertEqual(ideias.ideia(id)?.repositorio, "app", "a escolha da versão anterior do app vale")
        let outra = try XCTUnwrap(ideias.abrirInicial(escolhido: "p-antigo", repositorio: "app", projetos: [horta, feira]))
        XCTAssertEqual(ideias.ideia(outra)?.contexto, .projeto("p-feira"))
        XCTAssertEqual(ideias.ideia(outra)?.repositorio, "", "o repositório era de outro projeto")
        XCTAssertEqual(b.foto(), [:])
    }

    func testEmBrancoAdotaOPrincipal() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try XCTUnwrap(ideias.nova(contexto: .semProjeto, repositorio: ""))
        XCTAssertFalse(ideias.adotarPrincipal(id, projetos: []))
        XCTAssertTrue(ideias.adotarPrincipal(id, projetos: [horta, feira]))
        XCTAssertEqual(ideias.ideia(id)?.contexto, .projeto("p-feira"))
        XCTAssertFalse(ideias.adotarPrincipal(id, projetos: [horta]), "já tem projeto")
        XCTAssertEqual(b.foto(), [:])
        XCTAssertTrue(b.agendados.isEmpty, "adotar não grava")
    }

    func testNovaIdeiaNasceNoProjetoCerto() {
        func novo(_ aberta: ContextoSalvo?, _ projetos: [ProjetoCadastro]) -> ContextoSalvo {
            ContextoBrainstorm.daNovaIdeia(aberta: aberta, em: projetos)
        }
        XCTAssertEqual(novo(.projeto("p-horta"), [horta, feira]), .projeto("p-horta"))
        XCTAssertEqual(novo(.projeto("p-antigo"), [horta, feira]), .projeto("p-feira"))
        XCTAssertEqual(novo(.semProjeto, [horta, feira]), .projeto("p-feira"))
        XCTAssertEqual(novo(nil, [horta, feira]), .projeto("p-feira"))
        var parado = horta
        parado.ativo = false
        XCTAssertEqual(novo(.semProjeto, [parado]), .semProjeto)
        XCTAssertEqual(novo(.projeto("p-antigo"), []), .semProjeto)
    }

    func testNovaIdeiaUsaORepositorioPedido() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let vazia = try XCTUnwrap(ideias.nova(contexto: .projeto("p-horta"), repositorio: "app"))
        // Ir e voltar de projeto não mexe na escolha.
        XCTAssertEqual(ideias.abrir(projeto: "p-horta"), vazia)
        XCTAssertEqual(ideias.ideia(vazia)?.repositorio, "app")
        // Pedir outra devolve a mesma em branco, no repositório pedido agora.
        XCTAssertEqual(ideias.nova(contexto: .projeto("p-horta"), repositorio: ""), vazia)
        XCTAssertEqual(ideias.ideia(vazia)?.repositorio, "")
        XCTAssertEqual(b.foto(), [:])
    }

    // MARK: - Apagar

    func testApagarSoTocaAEscolhida() throws {
        let b = try Bancada()
        for n in 1...3 { try b.plantar(Self.completa(n)) }
        try b.plantar(Data("{quebrado".utf8), Self.uuid(7))
        let ideias = b.abrir()
        let antes = b.foto()
        try ideias.apagar(Self.uuid(2))
        XCTAssertEqual(b.lixo.map(\.lastPathComponent), [Self.uuid(2).uuidString])
        let some = Self.uuid(2).uuidString
        XCTAssertEqual(b.foto(), antes.filter { !$0.key.contains(some) })
        XCTAssertEqual(Set(ideias.lista(projeto: "p-horta")), [Self.uuid(1), Self.uuid(3)])
        XCTAssertNil(ideias.ideia(Self.uuid(2)))

        // Em branco não tem arquivo: some da memória, sem Lixeira.
        let vazia = try XCTUnwrap(ideias.nova(contexto: .semProjeto, repositorio: ""))
        try ideias.apagar(vazia)
        XCTAssertNil(ideias.ideia(vazia))
        XCTAssertEqual(b.lixo.count, 1)
    }

    func testLixeiraFalhaMantemAIdeia() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let ideias = b.abrir()
        let antes = b.foto()
        b.falhaDaLixeira = SemEspaco()
        XCTAssertThrowsError(try ideias.apagar(Self.uuid(1)))
        XCTAssertEqual(b.foto(), antes)
        XCTAssertEqual(ideias.lista(projeto: "p-horta"), [Self.uuid(1)])
        XCTAssertNotNil(ideias.mudar(Self.uuid(1)) { $0.ideia = "segue viva" })
    }

    /// O alerta promete a Lixeira: sem conseguir gravar, não há o que mover e a ideia fica.
    func testApagarIdeiaQueNuncaFoiSalvaNaoPerdeOTexto() throws {
        let b = try Bancada()
        let ideias = b.abrir()
        let id = try escrita(ideias, "nunca salva")
        b.falha = SemEspaco()
        XCTAssertThrowsError(try ideias.apagar(id)) { XCTAssertEqual($0.localizedDescription, "sem espaço") }
        XCTAssertEqual(ideias.ideia(id)?.ideia, "nunca salva")
        XCTAssertEqual(b.lixo, [])
        b.falha = nil
        try ideias.apagar(id)
        XCTAssertNil(ideias.ideia(id))
        XCTAssertEqual(b.lixo.count, 1)
    }

    func testApagarAvisaPendencia() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let ideias = b.abrir()
        let p = ideias.pendencias(Self.uuid(1))
        XCTAssertEqual(p.incertos, ["Avisar a hora da rega"])
        XCTAssertEqual(p.enviados.map(\.identifier), ["TST-12"])
        XCTAssertEqual(p.enviados.map(\.url), ["https://linear.example/TST-12"])
        let limpa = try escrita(ideias, "sem envio")
        XCTAssertTrue(ideias.pendencias(limpa).incertos.isEmpty)
        XCTAssertTrue(ideias.pendencias(limpa).enviados.isEmpty)
    }

    func testNaoApagaDuranteOEnvio() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let ideias = b.abrir()
        XCTAssertTrue(ideias.iniciarEnvio(Self.uuid(1)))
        XCTAssertThrowsError(try ideias.apagar(Self.uuid(1))) {
            XCTAssertEqual($0.localizedDescription, "Os cards estão sendo enviados ao Linear.")
        }
        XCTAssertEqual(ideias.travaApagar(Self.uuid(1)), "Os cards estão sendo enviados ao Linear.")
        XCTAssertEqual(b.lixo, [])
        ideias.terminarEnvio(Self.uuid(1))
        XCTAssertNil(ideias.travaApagar(Self.uuid(1)))
        try ideias.apagar(Self.uuid(1))
        XCTAssertEqual(b.lixo.count, 1)
    }

    func testGravacaoAgendadaNaoRessuscita() throws {
        let b = try Bancada()
        try b.plantar(Self.completa(1))
        let ideias = b.abrir()
        ideias.mudar(Self.uuid(1)) { $0.ideia = "última mudança" }
        try ideias.apagar(Self.uuid(1))
        b.dispararAgendados()
        ideias.salvarTudo()
        XCTAssertEqual(b.foto(), [:])
        // O que foi para a Lixeira tem a última mudança.
        let lixo = b.temp.url.appendingPathComponent("lixeira/\(Self.uuid(1).uuidString)/ideia.json")
        XCTAssertEqual(try ArquivoIdeia.ler(Data(contentsOf: lixo), pasta: Self.uuid(1)).ideia, "última mudança")
    }
}
