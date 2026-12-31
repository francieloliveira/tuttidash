import Foundation

/// Se o Claude entra na fila do Brainstorm. Só o valor: quem guarda a instância cuida da trava.
///
/// Depois do clique em "Entrar no Claude" o app não sabe quando o login termina. Até o Claude
/// responder, falta de login não o tira da fila: a tentativa seguinte pergunta a ele de novo.
public struct PresencaClaude: Equatable, Sendable {
    /// Claude sem login, ou o binário recusou o comando. Não entra nas próximas perguntas.
    public private(set) var fora = false
    private var esperandoLogin = false

    public init() {}

    /// A pessoa clicou para fazer o login.
    public mutating func pedirLogin() {
        fora = false
        esperandoLogin = true
    }

    /// Vale também para a pergunta que começou antes do clique e falhou depois dele.
    public mutating func faltouLogin() {
        if !esperandoLogin { fora = true }
    }

    /// Login não conserta binário que não conhece o comando.
    public mutating func comandoRecusado() { fora = true }

    public mutating func respondeu() { esperandoLogin = false }
}
