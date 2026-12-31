import Foundation

/// Por que o agente do Brainstorm não respondeu.
public enum FalhaBrainstorm: LocalizedError {
    case semRepo
    case semClaude
    case vazio
    case semLogin
    case saida(Int32, String)

    public var errorDescription: String? {
        switch self {
        case .semRepo:
            return "Sem pasta do projeto. Defina o repositório em Ajustes › Projetos."
        case .semClaude:
            return "Nenhum CLI de leitura no PATH (lane do revisor nem opencode)."
        case .vazio:
            return "O agente não devolveu texto."
        case .semLogin:
            return String(localized: "O Claude está sem login e o OpenCode não respondeu. Clique em «Entrar no Claude» para fazer o login.")
        case .saida(let c, let detalhe):
            let linha = detalhe.split(separator: "\n").first.map(String.init) ?? detalhe
            return "Agente (código \(c)): \(linha)"
        }
    }

    /// Pelo tipo do erro, nunca pelo texto. Quem chama destaca o botão de login; nada abre sozinho.
    public static func ehFaltaDeLogin(_ erro: Error) -> Bool {
        if case .semLogin? = erro as? FalhaBrainstorm { return true }
        return false
    }
}
