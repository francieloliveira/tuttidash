import Foundation

/// Lentes do Brainstorm: perguntas prontas que fazem a conversa produzir o que o card exige.
///
/// O card que sai do Brainstorm é um contrato (`CardBrainstorm`): objetivo, norte servido,
/// aceite com prova e fora de escopo. É o único enunciado que a lane lê e é contra ele que o
/// revisor julga o PR. Cada lente prepara uma parte desse contrato ainda na fase de ideia,
/// quando mudar custa uma frase e não uma rodada de lane.
///
/// O botão mostra o rótulo; o agente recebe o pedido inteiro.
public struct LenteBrainstorm: Identifiable, Equatable, Sendable {
    /// Parte do card que a lente prepara.
    public enum Parte: String, CaseIterable, Sendable {
        case norteServido
        case objetivo
        case aceite
        case foraDeEscopo
        case risco
    }

    public var id: String { rotulo }
    public let rotulo: String
    public let pedido: String
    public let parte: Parte
    /// Só faz sentido com o norte do projeto na conversa.
    public let exigeNorte: Bool

    public init(rotulo: String, pedido: String, parte: Parte, exigeNorte: Bool = false) {
        self.rotulo = rotulo
        self.pedido = pedido
        self.parte = parte
        self.exigeNorte = exigeNorte
    }

    public static let todas: [LenteBrainstorm] = [
        LenteBrainstorm(
            rotulo: "Testar contra o norte",
            pedido: "Teste a ideia contra o norte do projeto. Diga qual restrição, desempate ou «nunca se faz» ela "
                + "arrisca ferir e o que muda nela para caber. Diga também que trecho do objetivo ela move.",
            parte: .norteServido, exigeNorte: true),
        LenteBrainstorm(
            rotulo: "Menor fatia",
            pedido: "Qual é a menor fatia desta ideia que já entrega valor para quem usa e cabe num card. "
                + "Diga o resultado observável dela.",
            parte: .objetivo),
        LenteBrainstorm(
            rotulo: "Como provar",
            pedido: "Como alguém que não escreveu o código confere que isto funcionou. "
                + "Proponha critérios de aceite observáveis, que possam dar errado.",
            parte: .aceite),
        LenteBrainstorm(
            rotulo: "O que fica de fora",
            pedido: "O que esta ideia não deve fazer agora. Liste o que fica fora de escopo e o motivo de cada corte.",
            parte: .foraDeEscopo),
        LenteBrainstorm(
            rotulo: "Advogado do diabo",
            pedido: "Argumente contra: por que esta ideia não deveria ser feita, ou não agora. "
                + "Diga o que ela quebra, o que custa e o que tira da frente.",
            parte: .risco),
    ]

    /// Lentes para a tela. Sem norte ativo, a que depende dele não aparece.
    public static func disponiveis(temNorte: Bool) -> [LenteBrainstorm] {
        todas.filter { temNorte || !$0.exigeNorte }
    }
}
