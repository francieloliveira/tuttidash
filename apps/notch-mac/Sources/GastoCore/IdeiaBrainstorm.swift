import Foundation

// MARK: - Mensagem

public struct ChatMessage: Identifiable, Equatable {
    public var id = UUID()
    public var isAgent: Bool
    public var text: String
    /// O texto em português quando o balão mostra a tradução dele.
    public var original: String?
    public var itens: [String] = []
    public var itensUsados: Set<String> = []

    public init(id: UUID = UUID(), isAgent: Bool, text: String, original: String? = nil,
                itens: [String] = [], itensUsados: Set<String> = []) {
        self.id = id
        self.isAgent = isAgent
        self.text = text
        self.original = original
        self.itens = itens
        self.itensUsados = itensUsados
    }

    /// Fala do próprio app: na tela, no idioma dela; para o agente, em português.
    public static func doApp(_ texto: LocalizedStringResource) -> ChatMessage {
        ChatMessage(isAgent: true, text: String(localized: texto), original: texto.key)
    }

    /// O que entra na conversa enviada ao agente.
    public var paraAgente: String { original ?? text }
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
