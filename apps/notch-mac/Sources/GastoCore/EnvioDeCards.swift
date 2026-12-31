import Foundation

/// O card que o Linear confirmou.
public struct CardCriado: Equatable, Sendable {
    public var issueID: String
    public var identifier: String
    public var url: String?

    public init(issueID: String, identifier: String, url: String?) {
        self.issueID = issueID
        self.identifier = identifier
        self.url = url
    }
}

/// O que se sabe depois de pedir a criação de um card. Na dúvida é `incerto`: o custo é um
/// clique da pessoa; o contrário é card duplicado ou perdido.
public enum ResultadoEnvio: Equatable, Sendable {
    case criado(CardCriado)
    case naoCriado(String)
    case incerto(String)

    /// O `data` que o proxy devolveu. Criado exige `success`, `id` e `identifier`.
    public static func de(resposta: [String: Any]) -> ResultadoEnvio {
        let criacao = resposta["issueCreate"] as? [String: Any]
        let sucesso = criacao?["success"] as? Bool
        if sucesso == false { return .naoCriado(String(localized: "O Linear não criou o card")) }
        let card = criacao?["issue"] as? [String: Any]
        guard sucesso == true,
              let id = card?["id"] as? String, !CardBrainstorm.vazio(id),
              let numero = card?["identifier"] as? String, !CardBrainstorm.vazio(numero) else {
            return .incerto(String(localized: "O Linear respondeu sem confirmar o card"))
        }
        return .criado(CardCriado(issueID: id, identifier: numero, url: card?["url"] as? String))
    }

    /// A mensagem de erro do proxy (`proxy_linear.py`). Só as que provam que nada foi criado
    /// liberam o card; texto desconhecido é incerto.
    public static func de(erro: String) -> ResultadoEnvio {
        let provado = erro == "proxy do Linear indisponível"
            || erro.hasPrefix("Linear: operação negada")
            || erro.range(of: #"^Linear HTTP (?!408)4[0-9]{2}:"#, options: .regularExpression) != nil
        return provado ? .naoCriado(erro) : .incerto(erro)
    }
}

/// O que aconteceu num envio, para a tela contar.
public struct ResumoEnvio: Equatable, Sendable {
    public struct Falha: Equatable, Sendable {
        public var titulo: String
        public var motivo: String

        public init(titulo: String, motivo: String) {
            self.titulo = titulo
            self.motivo = motivo
        }
    }

    public var criados: [CardCriado] = []
    public var naoCriados: [Falha] = []
    /// Podem já estar no Linear; o motivo é o que ele ou o proxy respondeu.
    public var incertos: [Falha] = []
    /// Por que o envio parou antes do fim. `nil` = passou por todos.
    public var parou: String?

    public init() {}
}

/// Manda os cards de uma ideia, um por vez, com registro no disco antes e depois de cada um.
/// Sem o registro de antes, o card não sai.
public enum EnvioDeCards {
    @MainActor
    public static func enviar(ideia: UUID, cards: [UUID], em ideias: IdeiasSalvas,
                              criarIssue: (UserStory) async -> ResultadoEnvio) async -> ResumoEnvio {
        var resumo = ResumoEnvio()
        // A tela pode já ter começado, para buscar os ids do Linear antes.
        guard ideias.enviando == ideia || ideias.iniciarEnvio(ideia) else {
            resumo.parou = ideias.bloqueio ?? TravaBrainstorm.outraIdeiaEnviando
            return resumo
        }
        defer { ideias.terminarEnvio(ideia) }
        for id in cards {
            // A versão de agora, não a do clique. Card desmarcado ou removido no meio não vai.
            guard let card = ideias.mudar(ideia, { $0.comecarEnvio(id) }) ?? nil else { continue }
            do {
                try ideias.salvarAgora(ideia)
            } catch {
                ideias.mudar(ideia) { $0.terminarEnvio(id, .naoCriado(error.localizedDescription)) }
                resumo.parou = error.localizedDescription
                break
            }
            let resultado = await criarIssue(card)
            ideias.mudar(ideia) { $0.terminarEnvio(id, resultado) }
            // Se falhar, o disco ainda diz «enviando»: ao reabrir, o card é incerto.
            try? ideias.salvarAgora(ideia)
            switch resultado {
            case .criado(let c): resumo.criados.append(c)
            case .naoCriado(let motivo): resumo.naoCriados.append(.init(titulo: card.title, motivo: motivo))
            case .incerto(let motivo): resumo.incertos.append(.init(titulo: card.title, motivo: motivo))
            }
        }
        return resumo
    }
}

// MARK: - As marcas de envio da ideia

extension IdeiaBrainstorm {
    private func envio(_ card: UUID) -> Int? { enviados.firstIndex { $0.historiaID == card } }

    /// Cards do quadro que podem já estar no Linear.
    public var incertos: [UserStory] {
        quadro.cards.filter { c in enviados.contains { $0.historiaID == c.id && $0.fase == .incerto } }
    }

    public func ehIncerto(_ card: UUID) -> Bool { envio(card).map { enviados[$0].fase == .incerto } ?? false }

    /// Abrir, marcar, salvar e remover. Não vale para card a caminho, enviado ou incerto.
    public func podeMexer(_ card: UUID) -> Bool { envio(card) == nil }

    /// Marca o card como a caminho e devolve o que enviar. `nil` = não está marcado, saiu do
    /// quadro ou já tem marca de envio.
    public mutating func comecarEnvio(_ card: UUID) -> UserStory? {
        guard podeMexer(card), let c = quadro.cards.first(where: { $0.id == card }), c.approved else { return nil }
        enviados.append(EnvioSalvo(historiaID: card, titulo: c.title, fase: .enviando))
        return c
    }

    public mutating func terminarEnvio(_ card: UUID, _ r: ResultadoEnvio) {
        guard let n = envio(card), enviados[n].fase == .enviando else { return }
        switch r {
        case .criado(let c):
            enviados[n].fase = .enviado
            enviados[n].issueID = c.issueID
            enviados[n].identifier = c.identifier
            enviados[n].url = c.url
            quadro.cards.removeAll { $0.id == card }
        case .naoCriado:
            enviados.remove(at: n)
        case .incerto:
            enviados[n].fase = .incerto
            desmarcar(card)
        }
    }

    /// A pessoa olhou no Linear. Liberar não envia: é outro clique.
    public mutating func resolverIncerto(_ card: UUID, jaEsta: Bool) {
        guard let n = envio(card), enviados[n].fase == .incerto else { return }
        if jaEsta {
            enviados[n].fase = .enviado
            quadro.cards.removeAll { $0.id == card }
        } else {
            enviados.remove(at: n)
        }
    }

    /// O app fechou com o card a caminho: não se sabe se o Linear criou.
    mutating func interromperEnvios() {
        for n in enviados.indices where enviados[n].fase == .enviando {
            enviados[n].fase = .incerto
            desmarcar(enviados[n].historiaID)
        }
    }

    private mutating func desmarcar(_ card: UUID) {
        if let n = quadro.cards.firstIndex(where: { $0.id == card }) { quadro.cards[n].approved = false }
    }

    // MARK: Mexer nos cards

    public mutating func marcar(_ card: UUID, _ marcado: Bool) {
        guard podeMexer(card), let n = quadro.cards.firstIndex(where: { $0.id == card }) else { return }
        quadro.cards[n].approved = marcado
    }

    public mutating func marcarTodas(_ marcado: Bool) { quadro.cards.map(\.id).forEach { marcar($0, marcado) } }

    /// Salva a edição ou põe o card novo no começo. `false` = ele já foi, ou pode ter ido, ao
    /// Linear: inserir de novo criaria um segundo card.
    public mutating func guardarCard(_ card: UserStory) -> Bool {
        guard podeMexer(card.id) else { return false }
        if let n = quadro.cards.firstIndex(where: { $0.id == card.id }) {
            quadro.cards[n] = card
        } else {
            quadro.cards.insert(card, at: 0)
        }
        return true
    }

    public mutating func removerCard(_ card: UUID) -> Bool {
        guard podeMexer(card) else { return false }
        quadro.cards.removeAll { $0.id == card }
        return true
    }

    /// Quantos saíram.
    public mutating func removerMarcadas() -> Int {
        let antes = quadro.cards.count
        let saem = Set(quadro.cards.filter { $0.approved && podeMexer($0.id) }.map(\.id))
        quadro.cards.removeAll { saem.contains($0.id) }
        return antes - quadro.cards.count
    }
}
