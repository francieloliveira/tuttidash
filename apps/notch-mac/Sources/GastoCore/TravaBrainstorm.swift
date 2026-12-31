import Foundation

/// Por que uma ação do Brainstorm está travada. `nil` = liberada.
/// A tela usa o mesmo valor para desligar o botão e para dizer o motivo.
///
/// `base` é o que trava a ideia inteira (ver `base(bloqueio:contexto:)`): vem antes de tudo.
public enum TravaBrainstorm {
    /// Agente, cards e envio travados: outra cópia do app, ou ideia sem projeto ou repositório que valha.
    public static func base(bloqueio: String?, contexto: ContextoBrainstorm.Resolvido) -> String? {
        if let bloqueio { return bloqueio }
        switch contexto {
        case .pronto: return nil
        case .semProjeto:
            return String(localized: "Esta ideia não tem projeto. Você pode ler, editar o resumo e apagar.")
        case .foraDoCadastro:
            return String(localized: "O projeto desta ideia saiu do cadastro. Você pode ler, editar o resumo e apagar.")
        case .semRepositorio(let slug):
            return String(localized: "O repositório \(slug) saiu do projeto. Escolha outro para continuar.")
        }
    }

    public static func gerarHistorias(ideia: String, reescrevendo: Bool, fase: FaseCards, incertos: Int = 0,
                                      base: String? = nil) -> String? {
        if let base { return base }
        if let ocupado = ocupado(fase) { return ocupado }
        if incertos > 0 {
            return String(localized: "Há card que pode já estar no Linear. Resolva antes de gerar de novo.")
        }
        if reescrevendo { return montandoIdeia }
        if CardBrainstorm.vazio(ideia) {
            return String(localized: "Escreva a ideia ou use «Gerar ideia» para liberar as histórias.")
        }
        return nil
    }

    /// `temNovidade`: há conversa ou item marcado que ainda não entrou na ideia.
    public static func gerarIdeia(temNovidade: Bool, reescrevendo: Bool, respondendo: Bool,
                                  base: String? = nil) -> String? {
        if let base { return base }
        if reescrevendo { return montandoIdeia }
        if respondendo { return agenteRespondendo }
        if !temNovidade { return String(localized: "Não há conversa nova para juntar à ideia.") }
        return nil
    }

    /// O motivo único do cartão Ideia, que fala por «Gerar histórias» e por «Gerar ideia».
    /// Nunca manda usar «Gerar ideia» enquanto ela também está travada.
    public static func cartaoIdeia(ideia: String, temNovidade: Bool, reescrevendo: Bool, respondendo: Bool,
                                   fase: FaseCards, incertos: Int = 0, base: String? = nil) -> String? {
        if let base { return base }
        let daIdeia = gerarIdeia(temNovidade: temNovidade, reescrevendo: reescrevendo, respondendo: respondendo)
        if fase == .livre, incertos == 0, !reescrevendo, CardBrainstorm.vazio(ideia), daIdeia != nil {
            return respondendo ? agenteRespondendo
                : String(localized: "Escreva a ideia na caixa ou converse no chat para começar.")
        }
        return gerarHistorias(ideia: ideia, reescrevendo: reescrevendo, fase: fase, incertos: incertos) ?? daIdeia
    }

    public static func enviarMensagem(texto: String, respondendo: Bool, base: String? = nil) -> String? {
        if let base { return base }
        if respondendo { return agenteRespondendo }
        if CardBrainstorm.vazio(texto) { return String(localized: "Escreva a mensagem para enviar.") }
        return nil
    }

    public static func aprovar(marcados: Int, incompletos: Int, fase: FaseCards, outraEnviando: Bool = false,
                               base: String? = nil) -> String? {
        if let base { return base }
        if let ocupado = ocupado(fase) { return ocupado }
        if outraEnviando { return outraIdeiaEnviando }
        if marcados == 0 { return String(localized: "Marque um card para enviar ao Linear.") }
        if incompletos > 0 {
            return String(localized: "\(incompletos) cards marcados estão incompletos. Abra e complete o que falta.")
        }
        return nil
    }

    /// Adicionar e abrir card. Só a geração trava: um card criado ou editado durante ela seria
    /// substituído sem ter entrado na contagem da confirmação.
    public static func mexerNosCards(fase: FaseCards, base: String? = nil) -> String? {
        base ?? (fase == .gerando ? ocupado(fase) : nil)
    }

    /// Trocar zera os cards: durante o envio ou com card incerto, apagaria o que pode estar no Linear.
    public static func trocarRepositorio(fase: FaseCards, incertos: Int) -> String? {
        if fase == .enviando { return ocupado(fase) }
        if incertos > 0 {
            return String(localized: "Há card que pode já estar no Linear. Resolva antes de trocar de repositório.")
        }
        return nil
    }

    static var enviandoCards: String { String(localized: "Os cards estão sendo enviados ao Linear.") }
    static var outraIdeiaEnviando: String {
        String(localized: "Outra ideia está enviando cards ao Linear. Espere terminar.")
    }

    private static var montandoIdeia: String { String(localized: "O agente está montando a ideia.") }
    private static var agenteRespondendo: String { String(localized: "O agente está respondendo.") }

    private static func ocupado(_ fase: FaseCards) -> String? {
        switch fase {
        case .livre: return nil
        case .gerando: return String(localized: "As histórias estão sendo geradas.")
        case .enviando: return enviandoCards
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
