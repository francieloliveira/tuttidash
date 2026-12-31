import Foundation

/// O contexto de uma conversa do Brainstorm: o projeto do Linear e, quando ele tem mais
/// de um repositório (FRA-711), o repositório escolhido.
///
/// O projeto dá o norte e o destino dos cards no Linear. O repositório escolhido dá a
/// pasta que o agente lê e o slug que vira a etiqueta `repo:<slug>` do card — é por ela
/// que o dispatcher sabe em qual repositório trabalhar. Sem escolha (ou projeto de um
/// repositório só), vale o principal, e o card sai sem etiqueta, como sempre saiu.
///
/// A escolha é da tela: não mexe na config nem no projeto que o dispatcher trabalha.
public struct ContextoBrainstorm: Equatable, Sendable {
    public var projeto: ProjetoCadastro?
    public var repositorio: RepositorioCadastro?

    public init(projeto: ProjetoCadastro?, repositorio: RepositorioCadastro? = nil) {
        self.projeto = projeto
        // Repositório de outro projeto (slug reaproveitado) não vale: fica o principal.
        if let repositorio, let projeto, projeto.repos.contains(repositorio) {
            self.repositorio = repositorio
        } else {
            self.repositorio = nil
        }
    }

    /// Pasta que o agente lê e onde o norte mora.
    public var repo: String { repositorio?.repo ?? projeto?.repo ?? "" }

    /// Nome do projeto, para a tela.
    public var nome: String { projeto?.nome ?? "" }

    /// Arquivo de norte, relativo ao repositório.
    public var norte: String { projeto?.norte ?? "" }

    /// Slug da etiqueta; vazio = repositório principal do projeto.
    public var slug: String { repositorio?.slug ?? "" }

    /// Etiqueta a pôr no card; vazia = a principal (o dispatcher não precisa dela).
    public var etiquetaDeRepo: String { repositorio?.nomeDaEtiqueta ?? "" }

    /// Repositórios do projeto que podem virar etiqueta `repo:<slug>`.
    public var repositoriosDoProjeto: [RepositorioCadastro] {
        (projeto?.repos ?? []).filter { RepositorioCadastro.slugValido($0.slug) }
    }

    /// O projeto tem de 2 repositórios utilizáveis para cima: só aí há o que escolher.
    public var temEscolhaDeRepositorio: Bool { repositoriosDoProjeto.count > 1 }
}

extension ContextoBrainstorm {
    /// O contexto gravado na ideia, conferido com o cadastro de agora.
    public enum Resolvido: Equatable, Sendable {
        case pronto(ContextoBrainstorm)
        case semProjeto
        case foraDoCadastro
        /// O slug que saiu do projeto.
        case semRepositorio(String)
    }

    /// Projeto ou repositório que saiu do cadastro nunca vira o principal: o card iria ao lugar errado.
    public static func resolver(_ c: ContextoSalvo, repositorio: String, em projetos: [ProjetoCadastro]) -> Resolvido {
        guard case .projeto(let id) = c else { return .semProjeto }
        guard let projeto = projetos.first(where: { $0.projetoID == id }) else { return .foraDoCadastro }
        if repositorio.isEmpty { return .pronto(ContextoBrainstorm(projeto: projeto)) }
        guard let repo = projeto.repos.first(where: { $0.slug == repositorio }),
              RepositorioCadastro.slugValido(repo.slug) else { return .semRepositorio(repositorio) }
        return .pronto(ContextoBrainstorm(projeto: projeto, repositorio: repo))
    }

    /// Onde nasce «Nova ideia»: no projeto da ideia aberta; sem projeto que valha, no principal.
    public static func daNovaIdeia(aberta: ContextoSalvo?, em projetos: [ProjetoCadastro]) -> ContextoSalvo {
        if let aberta, case .pronto = resolver(aberta, repositorio: "", em: projetos) { return aberta }
        return ProjetosConfig.padrao(projetos).map { .projeto($0.projetoID) } ?? .semProjeto
    }

    /// O resumo que vale para `projeto`; vazio quando a ideia é de outro, ou de nenhum.
    public static func ideia(_ i: IdeiaBrainstorm, para projeto: ProjetoCadastro) -> String {
        guard i.contexto == .projeto(projeto.projetoID) else { return "" }
        return i.ideia.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// O esboço do Brainstorm que vale para `projeto`; vazio quando o contexto da tela é outro.
    /// Quem é o dono da ideia sai de `ProjetosConfig.contexto`, a mesma regra da página:
    /// sem escolha, ou com um id que saiu do cadastro, ela é do principal.
    public static func ideia(_ ideia: String, para projeto: ProjetoCadastro,
                             em projetos: [ProjetoCadastro], escolhido: String) -> String {
        guard ProjetosConfig.contexto(projetos, escolhido: escolhido)?.projetoID == projeto.projetoID else { return "" }
        return ideia.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
