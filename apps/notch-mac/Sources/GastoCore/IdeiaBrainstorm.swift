import Foundation

// MARK: - Ideia

/// De qual projeto é a ideia. Nunca texto vazio: no resto do app, vazio quer dizer «o principal».
public enum ContextoSalvo: Equatable, Hashable, Sendable {
    case semProjeto
    case projeto(String)

    /// `projeto("")` não é contexto: não grava nem abre.
    public var valido: Bool {
        if case .projeto(let id) = self { return !CardBrainstorm.vazio(id) }
        return true
    }
}

/// Um card que saiu, ou pode ter saído, para o Linear.
public struct EnvioSalvo: Equatable {
    public enum Fase: String, Sendable {
        case enviando, enviado
        /// Não se sabe se o Linear criou. Só a pessoa resolve.
        case incerto
    }

    public var historiaID: UUID
    public var titulo: String
    public var fase: Fase
    public var issueID: String?
    public var identifier: String?
    public var url: String?
    /// Quem bloqueia este card. Reservado: volta ao disco como veio.
    public var espera: [NSObject]

    public init(historiaID: UUID, titulo: String, fase: Fase, issueID: String? = nil, identifier: String? = nil,
                url: String? = nil, espera: [NSObject] = []) {
        self.historiaID = historiaID
        self.titulo = titulo
        self.fase = fase
        self.issueID = issueID
        self.identifier = identifier
        self.url = url
        self.espera = espera
    }
}

/// Uma ideia do Brainstorm: a conversa, o resumo, os cards e o que já foi ao Linear.
/// As regras ficam aqui; quem grava é `IdeiasSalvas` e o formato do disco é de `ArquivoIdeia`.
public struct IdeiaBrainstorm: Equatable {
    public let id: UUID
    public var contexto: ContextoSalvo
    /// Slug do repositório; vazio = o principal do projeto.
    public var repositorio: String
    public let criadaEm: Date
    public var alteradaEm: Date
    public var mensagens: [ChatMessage] = []
    /// O resumo: a caixa ao lado do chat.
    public var ideia = ""
    /// Quantas mensagens já entraram no resumo. O que vier depois acrescenta.
    public var mensagensNaIdeia = 0
    /// Itens marcados que já foram para o resumo.
    public var itensNaIdeia: Set<String> = []
    /// Cards ainda não enviados. O trabalho em curso sobre eles é só da memória.
    public var quadro = QuadroBrainstorm<UserStory>()
    /// O resumo que gerou os cards, para saber se ele mudou depois.
    public var resumoDosCards = ""
    public var enviados: [EnvioSalvo] = []
    /// Campos de primeiro nível que esta versão não conhece. Voltam ao disco iguais.
    var desconhecidos: [String: NSObject] = [:]

    // Só da memória: não vai ao disco nem muda `alteradaEm`.
    /// Mensagem digitada e não enviada.
    public var rascunho = ""
    /// Último resultado desta ideia. `nil` = parada.
    public var status: String?
    /// O agente está montando o resumo.
    public var reescrevendo = false
    /// A pergunta cuja resposta está a caminho neste processo.
    private var perguntaNoAr: UUID?

    public init(id: UUID, contexto: ContextoSalvo, repositorio: String, criadaEm: Date) {
        self.id = id
        self.contexto = contexto
        self.repositorio = repositorio
        self.criadaEm = ArquivoIdeia.emMilissegundos(criadaEm)
        self.alteradaEm = self.criadaEm
    }

    /// O que vai ao disco, para saber se houve mudança.
    var conteudo: IdeiaBrainstorm {
        var c = IdeiaBrainstorm(id: id, contexto: contexto, repositorio: repositorio, criadaEm: criadaEm)
        c.alteradaEm = alteradaEm
        c.mensagens = mensagens
        c.ideia = ideia
        c.mensagensNaIdeia = mensagensNaIdeia
        c.itensNaIdeia = itensNaIdeia
        c.quadro.cards = quadro.cards
        c.resumoDosCards = resumoDosCards
        c.enviados = enviados
        c.desconhecidos = desconhecidos
        return c
    }

    /// Nada para guardar.
    public var emBranco: Bool {
        mensagens.isEmpty && CardBrainstorm.vazio(ideia) && quadro.cards.isEmpty && enviados.isEmpty
            && desconhecidos.isEmpty
    }

    static let tetoTitulo = 60

    /// A primeira fala escrita pela pessoa; sem ela, o resumo; depois, o primeiro card.
    public var titulo: String {
        let fontes = [mensagens.first { !$0.isAgent && $0.original == nil }?.text, ideia, quadro.cards.first?.title]
        for fonte in fontes {
            let linha = (fonte ?? "").split(whereSeparator: \.isNewline).lazy
                .map { $0.trimmingCharacters(in: .whitespaces) }.first { !$0.isEmpty }
            guard let linha else { continue }
            return linha.count <= Self.tetoTitulo ? linha : linha.prefix(Self.tetoTitulo - 1) + "…"
        }
        return String(localized: "Ideia sem título")
    }
}

// MARK: - Respostas do agente

extension IdeiaBrainstorm {
    public var respondendo: Bool { perguntaNoAr != nil }

    /// A pergunta espera uma resposta que ninguém está buscando: o app fechou no meio.
    public func semResposta(_ m: ChatMessage) -> Bool { m.aguardando && m.id != perguntaNoAr }

    /// Só a última pergunta: reenviar uma antiga poria a resposta fora do lugar.
    public func podeReenviar(_ m: ChatMessage) -> Bool {
        semResposta(m) && !respondendo && mensagens.last { !$0.isAgent }?.id == m.id
    }

    /// Uma pergunta por ideia. Devolve o número dela, que a resposta traz de volta.
    public mutating func perguntar(_ texto: String, original: String?) -> UUID? {
        guard !respondendo, !CardBrainstorm.vazio(texto) else { return nil }
        let m = ChatMessage(isAgent: false, text: texto, original: original, aguardando: true)
        mensagens.append(m)
        perguntaNoAr = m.id
        return m.id
    }

    /// Põe de novo no ar a pergunta interrompida, sem repetir a mensagem.
    public mutating func reperguntar(_ mensagem: UUID) -> Bool {
        guard let m = mensagens.first(where: { $0.id == mensagem }), podeReenviar(m) else { return false }
        perguntaNoAr = mensagem
        return true
    }

    public mutating func responder(_ mensagem: UUID, texto: String, itens: [String]) {
        guard perguntaNoAr == mensagem else { return }
        perguntaNoAr = nil
        if let n = mensagens.firstIndex(where: { $0.id == mensagem }) { mensagens[n].aguardando = false }
        mensagens.append(ChatMessage(isAgent: true, text: texto, itens: itens))
    }

    public enum DesfechoResumo: Equatable, Sendable { case trocada, editadaNoMeio, vazia }

    /// O resumo só é trocado se ainda é o `base` do pedido. `ate`: mensagens que entraram nele.
    @discardableResult
    public mutating func receberIdeia(_ texto: String, base: String, ate: Int, itens: [String]) -> DesfechoResumo {
        reescrevendo = false
        let limpo = texto.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !limpo.isEmpty else { return .vazia }
        guard ideia == base else { return .editadaNoMeio }
        ideia = limpo
        mensagensNaIdeia = max(mensagensNaIdeia, ate)
        itensNaIdeia.formUnion(itens)
        return .trocada
    }

    /// Card incerto trava: a geração o apagaria sem ninguém saber se ele está no Linear.
    public mutating func pedirGeracao(confirmado: Bool = false) -> Int? {
        guard incertos.isEmpty else { return nil }
        return quadro.pedirGeracao(confirmado: confirmado)
    }

    /// `resumo`: o texto que foi no pedido, não o que está na caixa agora.
    public mutating func receberCards(_ pedido: Int, _ cards: [UserStory]?,
                                      resumo: String) -> QuadroBrainstorm<UserStory>.Desfecho {
        let desfecho = quadro.receber(pedido, cards)
        if case .substituidos = desfecho { resumoDosCards = resumo }
        return desfecho
    }

    /// Os cards são do repositório anterior: saem, e a geração em curso deixa de valer.
    /// Recusa durante o envio e com card incerto (`TravaBrainstorm.trocarRepositorio`).
    public mutating func trocarRepositorio(_ slug: String) -> Bool {
        guard slug != repositorio, quadro.fase != .enviando, incertos.isEmpty else { return false }
        repositorio = slug
        quadro.invalidarGeracao()
        quadro.cards = []
        resumoDosCards = ""
        return true
    }
}

// MARK: - Mensagem

public struct ChatMessage: Identifiable, Equatable {
    public var id = UUID()
    public var isAgent: Bool
    public var text: String
    /// O texto em português quando o balão mostra a tradução dele.
    public var original: String?
    public var itens: [String] = []
    public var itensUsados: Set<String> = []
    /// Pergunta cuja resposta ainda não entrou.
    public var aguardando = false

    public init(id: UUID = UUID(), isAgent: Bool, text: String, original: String? = nil,
                itens: [String] = [], itensUsados: Set<String> = [], aguardando: Bool = false) {
        self.id = id
        self.isAgent = isAgent
        self.text = text
        self.original = original
        self.itens = itens
        self.itensUsados = itensUsados
        self.aguardando = aguardando
    }

    /// Fala do próprio app: na tela, no idioma dela; para o agente, em português.
    public static func doApp(_ texto: LocalizedStringResource) -> ChatMessage {
        ChatMessage(isAgent: true, text: String(localized: texto), original: texto.key)
    }

    /// O que entra na conversa enviada ao agente.
    public var paraAgente: String { original ?? text }

    /// O que o agente recebe quando esta é a pergunta. Botão pronto manda o pedido inteiro.
    public var pedidoAoAgente: String {
        LenteBrainstorm.todas.first { $0.rotulo == original }?.pedido ?? paraAgente
    }
}

// MARK: - Card

/// Esforço do card — mesmos nomes do grupo Linear `esforco` / dispatcher.
public enum EsforcoHistoria: String, CaseIterable, Identifiable, Hashable, Sendable {
    case baixo, medio, alto
    public var id: String { rawValue }
    public var rotuloTag: String {
        switch self {
        case .baixo: return "baixo"
        case .medio: return "medio"
        case .alto: return "alto"
        }
    }
}

public struct UserStory: Identifiable, Hashable, Sendable {
    public var id: UUID
    public var title: String
    public var description: String
    public var acceptanceCriteria: [String]
    public var priority: Int
    public var estimate: Int
    public var esforco: EsforcoHistoria
    public var lane: String
    public var approved: Bool
    // Contrato do card (PRD do norte, fase 2).
    public var objetivo: String
    public var norteServido: String
    public var prova: String
    public var foraDeEscopo: [String]
    public var arquivos: [String]
    public var dependencias: [String]

    public init(id: UUID = UUID(), title: String, description: String, acceptanceCriteria: [String],
                priority: Int, estimate: Int, esforco: EsforcoHistoria, lane: String, approved: Bool = false,
                objetivo: String = "", norteServido: String = "", prova: String = "",
                foraDeEscopo: [String] = [], arquivos: [String] = [], dependencias: [String] = []) {
        self.id = id
        self.title = title
        self.description = description
        self.acceptanceCriteria = acceptanceCriteria
        self.priority = priority
        self.estimate = estimate
        self.esforco = esforco
        self.lane = lane
        self.approved = approved
        self.objetivo = objetivo
        self.norteServido = norteServido
        self.prova = prova
        self.foraDeEscopo = foraDeEscopo
        self.arquivos = arquivos
        self.dependencias = dependencias
    }

    /// O que falta para aprovar. Vazio = completo.
    public func faltando(norteAtivo: Bool) -> [CardBrainstorm.Falta] {
        CardBrainstorm.faltando(objetivo: objetivo, aceite: acceptanceCriteria, foraDeEscopo: foraDeEscopo,
                                norteServido: norteServido, norteAtivo: norteAtivo)
    }

    /// Texto que vai para o Linear: o único que o agente da lane lê.
    public var descricaoLinear: String {
        CardBrainstorm.corpo(objetivo: objetivo, norteServido: norteServido, historia: description,
                             aceite: acceptanceCriteria, prova: prova, foraDeEscopo: foraDeEscopo,
                             arquivos: arquivos, dependencias: dependencias,
                             esforco: esforco.rawValue, lane: lane)
    }
}
