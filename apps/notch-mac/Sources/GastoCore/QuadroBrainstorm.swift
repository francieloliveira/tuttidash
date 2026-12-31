import Foundation

/// O trabalho que corre sobre os cards do Brainstorm. Um por vez.
public enum FaseCards: Equatable, Sendable { case livre, gerando, enviando }

/// Os cards do Brainstorm que ainda não foram ao Linear e o trabalho que corre sobre eles.
///
/// A regra fica aqui, e não na tela, para ter teste: quem substitui os cards, quando pede
/// confirmação e qual resposta ainda vale.
public struct QuadroBrainstorm<Card> {
    public enum Desfecho: Equatable, Sendable { case descartada, mantidos, substituidos(Int) }

    public var cards: [Card] = []
    public private(set) var fase: FaseCards = .livre
    /// Quantos cards a geração pedida vai substituir, à espera do «sim».
    public private(set) var confirmacao: Int?
    /// Número da geração em curso. É só dos cards: o chat tem o dele (`conversaGeracao`).
    private var numero = 0

    public init() {}

    /// Começa a gerar e devolve o número do pedido. `nil` = não começou: há outro trabalho em
    /// curso, ou há cards na tela e `confirmacao` passou a dizer quantos serão substituídos.
    public mutating func pedirGeracao(confirmado: Bool = false) -> Int? {
        guard fase == .livre else { return nil }
        guard cards.isEmpty || confirmado else {
            confirmacao = cards.count
            return nil
        }
        confirmacao = nil
        numero += 1
        fase = .gerando
        return numero
    }

    public mutating func cancelarConfirmacao() { confirmacao = nil }

    /// Fim de uma geração. `nil` ou vazio = falha ou resposta sem cards aproveitáveis: os
    /// anteriores ficam. A resposta de um pedido que já não vale não mexe em nada, nem na fase.
    public mutating func receber(_ pedido: Int, _ novos: [Card]?) -> Desfecho {
        guard pedido == numero, fase == .gerando else { return .descartada }
        fase = .livre
        guard let novos, !novos.isEmpty else { return .mantidos }
        cards = novos
        return .substituidos(novos.count)
    }

    /// `false` = há outro trabalho em curso.
    public mutating func iniciarEnvio() -> Bool {
        guard fase == .livre else { return false }
        fase = .enviando
        return true
    }

    public mutating func terminarEnvio() {
        if fase == .enviando { fase = .livre }
    }

    /// Trocar de repositório, de projeto ou limpar tudo: a resposta em curso deixa de valer.
    /// Um envio não para por isso, e a tela continua ocupada até ele terminar.
    public mutating func invalidarGeracao() {
        numero += 1
        confirmacao = nil
        if fase == .gerando { fase = .livre }
    }
}

extension QuadroBrainstorm: Equatable where Card: Equatable {}
