import Foundation

/// Consulta das versões na internet, só quando a pessoa clica em «Conferir de novo» em Ajustes.
///
/// O pedido não depende de a operação estar ligada, e a API não recebe esse estado. Quem consulta e
/// grava é o verificador do pacote (`gasto_lanes/atualizacao_cli.py`); aqui só se lança e traduz a saída.
public actor ConsultaVersoesCLI {
    public enum Gesto: Sendable { case abrir, voltarAoApp, clique }
    public enum Resultado: Equatable, Sendable {
        case feita, semResposta, moduloIndisponivel, falhou

        /// O que dizer embaixo da lista. nil = deu certo: as linhas já mostram o resultado.
        public var aviso: String? {
            switch self {
            case .feita: return nil
            case .semResposta: return String(localized: "Não consegui consultar todas as versões agora. Nas que falharam, vale o último dado, com a data.")
            case .moduloIndisponivel: return String(localized: "O verificador de versões não está no app ou foi recusado. Reinstale o TuttiDash.")
            case .falhou: return String(localized: "A consulta de versões falhou. Vale o último dado gravado.")
            }
        }
    }

    /// A do app. Uma só: quem sai da seção e volta durante a consulta não abre outro processo.
    public static let doApp = ConsultaVersoesCLI()

    public static let relativo = "gasto_lanes/atualizacao_cli.py"

    private let localizar: @Sendable () -> URL?
    private let executar: @Sendable (String, [String]) -> Int32
    private var emAndamento: Task<Resultado, Never>?
    /// Cliques à espera da consulta em andamento.
    private(set) var esperando = 0

    /// `executar` pode bloquear: roda numa fila própria, fora da thread da interface.
    public init(localizar: @escaping @Sendable () -> URL? = { ConsultaVersoesCLI.moduloDoPacote() },
                executar: @escaping @Sendable (String, [String]) -> Int32 = { Subprocesso.rodar($0, $1).codigo }) {
        self.localizar = localizar
        self.executar = executar
    }

    /// Clique durante uma consulta não lança outra: espera a que já roda e devolve o mesmo resultado.
    /// `nil` = o gesto não consulta.
    public func pedir(_ gesto: Gesto) async -> Resultado? {
        guard gesto == .clique else { return nil }
        if let emAndamento {
            esperando += 1
            defer { esperando -= 1 }
            return await emAndamento.value
        }
        let consulta = Task {
            let r = await lancar()
            // Aqui, e não em quem pediu: o próximo clique depois do fim tem de lançar de novo.
            emAndamento = nil
            return r
        }
        emAndamento = consulta
        return await consulta.value
    }

    private func lancar() async -> Resultado {
        guard let modulo = localizar() else { return .moduloIndisponivel }
        let executar = self.executar
        let codigo = await withCheckedContinuation { fim in
            DispatchQueue.global(qos: .userInitiated).async {
                fim.resume(returning: executar("/usr/bin/python3", ["-I", "-B", modulo.path, "--verificar", "--agora"]))
            }
        }
        switch codigo {
        case 0: return .feita
        case 3, SIGALRM: return .semResposta  // o sinal é o limite de 90 s do verificador
        case 2: return .moduloIndisponivel
        default: return .falhou
        }
    }

    /// O módulo dentro do pacote deste app. Atalho que leve para fora dele não vale.
    public static func moduloDoPacote(_ bundle: Bundle = .main) -> URL? {
        guard let url = ScriptsDoBundle.url(relativo, bundle: bundle), let recursos = bundle.resourceURL else { return nil }
        let controle = recursos.resolvingSymlinksInPath().appendingPathComponent("controle").path
        return url.resolvingSymlinksInPath().path == controle + "/" + relativo ? url : nil
    }
}
