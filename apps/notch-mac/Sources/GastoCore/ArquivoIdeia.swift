import CoreFoundation
import Foundation

/// Por que uma ideia do disco não abriu. O arquivo dela não é regravado.
public enum ProblemaIdeia: Error, Equatable, Sendable {
    /// JSON quebrado, campo que falta, tipo errado ou valor desconhecido.
    case ilegivel
    /// Gravada por uma versão mais nova do app.
    case versaoMaior(Int)
}

/// O formato de `ideia.json`. Recusa o que não entende: recusar vence adivinhar.
///
/// Campo novo cuja falta é inofensiva continua no `schema` 1. Valor que a versão antiga não pode
/// ignorar sobe o número.
public enum ArquivoIdeia {
    public static let schema = 1

    private static let conhecidos: Set<String> = [
        "schema", "id", "titulo", "criadaEm", "alteradaEm", "contexto", "repositorio", "mensagens", "ideia",
        "mensagensNaIdeia", "itensNaIdeia", "historias", "resumoDosCards", "enviados",
    ]

    // MARK: Ler

    /// `pasta`: o nome da pasta de onde os dados vieram. O id de dentro tem de ser o mesmo.
    public static func ler(_ dados: Data, pasta: UUID) throws -> IdeiaBrainstorm {
        guard let raiz = try? JSONSerialization.jsonObject(with: dados) as? [String: Any] else {
            throw ProblemaIdeia.ilegivel
        }
        let o = Leitor(raiz)
        let versao = try o.inteiro("schema")
        guard versao <= schema else { throw ProblemaIdeia.versaoMaior(versao) }
        let id = try o.uuid("id")
        guard versao == schema, id == pasta else { throw ProblemaIdeia.ilegivel }

        var i = IdeiaBrainstorm(id: id, contexto: try contexto(o.objeto("contexto")),
                                repositorio: try o.texto("repositorio"), criadaEm: try o.data("criadaEm"))
        i.alteradaEm = try o.data("alteradaEm")
        i.mensagens = try o.lista("mensagens").map(mensagem)
        i.ideia = try o.texto("ideia")
        i.mensagensNaIdeia = try o.inteiro("mensagensNaIdeia")
        guard i.mensagensNaIdeia >= 0 else { throw ProblemaIdeia.ilegivel }
        i.itensNaIdeia = Set(try o.textos("itensNaIdeia"))
        i.quadro.cards = try o.lista("historias").map(card)
        i.resumoDosCards = try o.texto("resumoDosCards")
        i.enviados = try o.lista("enviados").map(envio)
        i.desconhecidos = raiz.filter { !conhecidos.contains($0.key) }.compactMapValues { $0 as? NSObject }
        i.interromperEnvios()
        return i
    }

    private static func contexto(_ o: Leitor) throws -> ContextoSalvo {
        let lido: ContextoSalvo
        switch try o.texto("tipo") {
        case "semProjeto": lido = .semProjeto
        case "projeto": lido = .projeto(try o.texto("id"))
        default: throw ProblemaIdeia.ilegivel
        }
        guard lido.valido else { throw ProblemaIdeia.ilegivel }
        return lido
    }

    private static func mensagem(_ o: Leitor) throws -> ChatMessage {
        ChatMessage(id: try o.uuid("id"), isAgent: try o.logico("agente"), text: try o.texto("texto"),
                    original: try o.textoOuNada("original"), itens: try o.textos("itens"),
                    itensUsados: Set(try o.textos("itensUsados")), aguardando: try o.logico("aguardando"))
    }

    private static func card(_ o: Leitor) throws -> UserStory {
        guard let esforco = EsforcoHistoria(rawValue: try o.texto("esforco")) else { throw ProblemaIdeia.ilegivel }
        return UserStory(
            id: try o.uuid("id"), title: try o.texto("titulo"), description: try o.texto("descricao"),
            acceptanceCriteria: try o.textos("aceite"), priority: try o.inteiro("prioridade"),
            estimate: try o.inteiro("estimativa"), esforco: esforco, lane: try o.texto("lane"),
            approved: try o.logico("incluido"), objetivo: try o.texto("objetivo"),
            norteServido: try o.texto("norteServido"), prova: try o.texto("prova"),
            foraDeEscopo: try o.textos("foraDeEscopo"), arquivos: try o.textos("arquivos"),
            dependencias: try o.textos("dependencias"))
    }

    private static func envio(_ o: Leitor) throws -> EnvioSalvo {
        guard let fase = EnvioSalvo.Fase(rawValue: try o.texto("fase")) else { throw ProblemaIdeia.ilegivel }
        return EnvioSalvo(historiaID: try o.uuid("historiaID"), titulo: try o.texto("titulo"), fase: fase,
                          issueID: try o.textoOuNada("issueID"), identifier: try o.textoOuNada("identifier"),
                          url: try o.textoOuNada("url"), espera: try o.brutos("espera"))
    }

    // MARK: Escrever

    public static func escrever(_ i: IdeiaBrainstorm) throws -> Data {
        guard i.contexto.valido else { throw ProblemaIdeia.ilegivel }
        var o: [String: Any] = i.desconhecidos
        o["schema"] = schema
        o["id"] = i.id.uuidString
        o["titulo"] = i.titulo
        o["criadaEm"] = texto(i.criadaEm)
        o["alteradaEm"] = texto(i.alteradaEm)
        switch i.contexto {
        case .semProjeto: o["contexto"] = ["tipo": "semProjeto"]
        case .projeto(let id): o["contexto"] = ["tipo": "projeto", "id": id]
        }
        o["repositorio"] = i.repositorio
        o["mensagens"] = i.mensagens.map { m -> [String: Any] in
            ["id": m.id.uuidString, "agente": m.isAgent, "texto": m.text, "original": m.original ?? NSNull(),
             "itens": m.itens, "itensUsados": m.itensUsados.sorted(), "aguardando": m.aguardando]
        }
        o["ideia"] = i.ideia
        o["mensagensNaIdeia"] = i.mensagensNaIdeia
        o["itensNaIdeia"] = i.itensNaIdeia.sorted()
        o["historias"] = i.quadro.cards.map { c -> [String: Any] in
            ["id": c.id.uuidString, "titulo": c.title, "descricao": c.description, "aceite": c.acceptanceCriteria,
             "prioridade": c.priority, "estimativa": c.estimate, "esforco": c.esforco.rawValue, "lane": c.lane,
             "incluido": c.approved, "objetivo": c.objetivo, "norteServido": c.norteServido, "prova": c.prova,
             "foraDeEscopo": c.foraDeEscopo, "arquivos": c.arquivos, "dependencias": c.dependencias]
        }
        o["resumoDosCards"] = i.resumoDosCards
        o["enviados"] = i.enviados.map { e -> [String: Any] in
            ["historiaID": e.historiaID.uuidString, "titulo": e.titulo, "fase": e.fase.rawValue,
             "issueID": e.issueID ?? NSNull(), "identifier": e.identifier ?? NSNull(), "url": e.url ?? NSNull(),
             "espera": e.espera]
        }
        return try JSONSerialization.data(withJSONObject: o, options: [.sortedKeys, .withoutEscapingSlashes])
    }

    // MARK: Datas

    /// O disco guarda milissegundos: a data da memória já nasce assim, para voltar igual.
    public static func emMilissegundos(_ d: Date) -> Date {
        Date(timeIntervalSince1970: (d.timeIntervalSince1970 * 1_000).rounded() / 1_000)
    }

    private static let formato: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    /// `2026-12-31T11:24:00.000Z`. Os milissegundos são montados à parte: o formatador os trunca.
    static func texto(_ d: Date) -> String {
        let total = Int64((d.timeIntervalSince1970 * 1_000).rounded())
        let ms = ((total % 1_000) + 1_000) % 1_000
        let segundos = formato.string(from: Date(timeIntervalSince1970: Double((total - ms) / 1_000)))
        return segundos.dropLast() + String(format: ".%03dZ", Int(ms))
    }

    static func data(_ s: String) -> Date? {
        let partes = s.split(separator: ".", omittingEmptySubsequences: false)
        guard partes.count == 2, partes[1].count == 4, partes[1].hasSuffix("Z"), let ms = Int(partes[1].dropLast()),
              ms >= 0, let base = formato.date(from: partes[0] + "Z") else { return nil }
        return Date(timeIntervalSince1970: (base.timeIntervalSince1970 * 1_000 + Double(ms)) / 1_000)
    }
}

/// Um objeto JSON com tipo conferido. `NSNumber` aceita `true` como 1 e 1 como `true`; aqui não.
private struct Leitor {
    private let campos: [String: Any]

    init(_ campos: [String: Any]) { self.campos = campos }

    private func campo<T>(_ chave: String, _ tipo: T.Type = T.self) throws -> T {
        guard let v = campos[chave] as? T else { throw ProblemaIdeia.ilegivel }
        return v
    }

    private static func ehLogico(_ n: NSNumber) -> Bool { CFGetTypeID(n) == CFBooleanGetTypeID() }

    func texto(_ chave: String) throws -> String { try campo(chave) }
    func textos(_ chave: String) throws -> [String] { try campo(chave) }
    func brutos(_ chave: String) throws -> [NSObject] { try campo(chave) }
    func objeto(_ chave: String) throws -> Leitor { Leitor(try campo(chave)) }
    func lista(_ chave: String) throws -> [Leitor] { try campo(chave, [[String: Any]].self).map(Leitor.init) }

    /// Ausente ou `null` = sem valor.
    func textoOuNada(_ chave: String) throws -> String? {
        guard let v = campos[chave], !(v is NSNull) else { return nil }
        guard let s = v as? String else { throw ProblemaIdeia.ilegivel }
        return s
    }

    func inteiro(_ chave: String) throws -> Int {
        let n: NSNumber = try campo(chave)
        guard !Self.ehLogico(n), let i = Int(exactly: n.doubleValue) else { throw ProblemaIdeia.ilegivel }
        return i
    }

    func logico(_ chave: String) throws -> Bool {
        let n: NSNumber = try campo(chave)
        guard Self.ehLogico(n) else { throw ProblemaIdeia.ilegivel }
        return n.boolValue
    }

    func uuid(_ chave: String) throws -> UUID {
        guard let id = UUID(uuidString: try texto(chave)) else { throw ProblemaIdeia.ilegivel }
        return id
    }

    func data(_ chave: String) throws -> Date {
        guard let d = ArquivoIdeia.data(try texto(chave)) else { throw ProblemaIdeia.ilegivel }
        return d
    }
}
