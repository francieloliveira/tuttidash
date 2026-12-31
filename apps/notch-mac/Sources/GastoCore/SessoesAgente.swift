import Foundation

/// A sessão do agente de cada ideia e papel. Só na memória: depois de reabrir o app, a primeira
/// mensagem abre sessão nova com o prompt completo. Só o valor: quem guarda cuida da trava.
public struct SessoesAgente {
    private struct Chave: Hashable {
        var ideia: UUID
        var papel: BrainstormCLI.Papel
    }

    private struct Memoria {
        var pasta: String
        var cli: String
        var sessao: String?
    }

    private var memorias: [Chave: Memoria] = [:]

    public init() {}

    /// O CLI que já respondeu e a sessão dele. `nil` = nunca respondeu, ou foi em outra pasta.
    public func ler(ideia: UUID, papel: BrainstormCLI.Papel, pasta: String) -> (cli: String, sessao: String?)? {
        guard let m = memorias[Chave(ideia: ideia, papel: papel)], m.pasta == pasta else { return nil }
        return (m.cli, m.sessao)
    }

    /// O norte é uma chamada só e não retoma sessão.
    public mutating func lembrar(ideia: UUID, papel: BrainstormCLI.Papel, pasta: String, cli: String,
                                 sessao: String?) {
        guard papel != .norte else { return }
        memorias[Chave(ideia: ideia, papel: papel)] =
            Memoria(pasta: pasta, cli: cli, sessao: BrainstormCLI.sessaoUtil(sessao))
    }

    /// Claude sem login ou comando recusado: as sessões dele não servem mais, em nenhuma ideia.
    public mutating func esquecerClaude() { memorias = memorias.filter { $0.value.cli != "claude" } }

    public mutating func esquecer(ideia: UUID) { memorias = memorias.filter { $0.key.ideia != ideia } }
}
