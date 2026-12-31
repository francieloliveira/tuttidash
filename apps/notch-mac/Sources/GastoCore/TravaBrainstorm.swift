import Foundation

/// Por que uma ação do Brainstorm está travada. `nil` = liberada.
/// A tela usa o mesmo valor para desligar o botão e para dizer o motivo.
public enum TravaBrainstorm {
    public static func gerarHistorias(ideia: String, reescrevendo: Bool, fase: FaseCards) -> String? {
        if let ocupado = ocupado(fase) { return ocupado }
        if reescrevendo { return montandoIdeia }
        if CardBrainstorm.vazio(ideia) {
            return String(localized: "Escreva a ideia ou use «Gerar ideia» para liberar as histórias.")
        }
        return nil
    }

    /// `temNovidade`: há conversa ou item marcado que ainda não entrou na ideia.
    public static func gerarIdeia(temNovidade: Bool, reescrevendo: Bool, respondendo: Bool) -> String? {
        if reescrevendo { return montandoIdeia }
        if respondendo { return agenteRespondendo }
        if !temNovidade { return String(localized: "Não há conversa nova para juntar à ideia.") }
        return nil
    }

    /// O motivo único do cartão Ideia, que fala por «Gerar histórias» e por «Gerar ideia».
    /// Nunca manda usar «Gerar ideia» enquanto ela também está travada.
    public static func cartaoIdeia(ideia: String, temNovidade: Bool, reescrevendo: Bool, respondendo: Bool,
                                   fase: FaseCards) -> String? {
        let daIdeia = gerarIdeia(temNovidade: temNovidade, reescrevendo: reescrevendo, respondendo: respondendo)
        if fase == .livre, !reescrevendo, CardBrainstorm.vazio(ideia), daIdeia != nil {
            return respondendo ? agenteRespondendo
                : String(localized: "Escreva a ideia na caixa ou converse no chat para começar.")
        }
        return gerarHistorias(ideia: ideia, reescrevendo: reescrevendo, fase: fase) ?? daIdeia
    }

    public static func enviarMensagem(texto: String, respondendo: Bool) -> String? {
        if respondendo { return agenteRespondendo }
        if CardBrainstorm.vazio(texto) { return String(localized: "Escreva a mensagem para enviar.") }
        return nil
    }

    public static func aprovar(marcados: Int, incompletos: Int, fase: FaseCards) -> String? {
        if let ocupado = ocupado(fase) { return ocupado }
        if marcados == 0 { return String(localized: "Marque um card para enviar ao Linear.") }
        if incompletos > 0 {
            return String(localized: "\(incompletos) cards marcados estão incompletos. Abra e complete o que falta.")
        }
        return nil
    }

    /// Adicionar e abrir card. Só a geração trava: um card criado ou editado durante ela seria
    /// substituído sem ter entrado na contagem da confirmação.
    public static func mexerNosCards(fase: FaseCards) -> String? {
        fase == .gerando ? ocupado(fase) : nil
    }

    private static var montandoIdeia: String { String(localized: "O agente está montando a ideia.") }
    private static var agenteRespondendo: String { String(localized: "O agente está respondendo.") }

    private static func ocupado(_ fase: FaseCards) -> String? {
        switch fase {
        case .livre: return nil
        case .gerando: return String(localized: "As histórias estão sendo geradas.")
        case .enviando: return String(localized: "Os cards estão sendo enviados ao Linear.")
        }
    }

    /// O que aparece no lugar de status.
    public struct Linhas: Equatable, Sendable {
        public var status: String?
        public var motivo: String?

        public init(status: String?, motivo: String?) {
            self.status = status
            self.motivo = motivo
        }
    }

    /// O motivo só toma o lugar do texto de tela parada. Resultado e erro continuam à vista.
    public static func linhas(status: String, parado: String, motivo: String?) -> Linhas {
        guard let motivo else { return Linhas(status: status, motivo: nil) }
        return Linhas(status: status == parado || status == motivo ? nil : status, motivo: motivo)
    }
}
