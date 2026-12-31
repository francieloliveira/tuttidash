import Darwin
import Foundation

/// Versões de um CLI das lanes, como o verificador gravou (`gasto_lanes/atualizacao_cli.py`).
///
/// O arquivo fica numa pasta que uma lane consegue reescrever. Por isso nada dele vai direto para a
/// tela: os textos saem de códigos conhecidos, e versão e data só passam no formato exato.
/// A comparação de versões existe só no Python; aqui a situação chega pronta.
public struct VersaoCLI: Equatable, Sendable {
    enum Origem: String, Sendable { case claude, grok, homebrew, npm, app, outra }
    enum Situacao: String, Sendable {
        case emDia = "em_dia", haVersaoNova = "ha_versao_nova", atrasado, soAviso = "so_aviso", semDado = "sem_dado"
    }
    enum Motivo: String, Sendable { case nenhum = "", origem, tap }

    var origem: Origem?
    var instalada: String?
    var disponivel: String?
    var disponivelEm: Date?
    var situacao: Situacao = .semDado
    var motivo: Motivo = .nenhum

    /// CLI sem entrada no arquivo, ou com entrada fora do formato.
    public static let semDado = VersaoCLI()

    /// `Homebrew · instalada 2.0.29 · disponível 2.5.1 · dado de 31/12 08:24`
    public func linha(fuso: TimeZone = .current) -> String {
        var partes: [String] = []
        if let origem { partes.append(Self.rotulo(origem)) }
        partes.append(instalada.map { String(localized: "instalada \($0)") } ?? String(localized: "instalada: sem dado"))
        if let disponivel, let disponivelEm {
            // O Claude instalado costuma estar à frente do canal estável: «disponível» pareceria erro.
            partes.append(origem == .claude ? String(localized: "canal estável \(disponivel)")
                                            : String(localized: "disponível \(disponivel)"))
            let f = DateFormatter()
            f.locale = Locale(identifier: "en_US_POSIX")
            f.timeZone = fuso
            f.dateFormat = "dd/MM HH:mm"
            partes.append(String(localized: "dado de \(f.string(from: disponivelEm))"))
        } else {
            partes.append(String(localized: "disponível: sem dado"))
        }
        return partes.joined(separator: " · ")
    }

    public var textoSituacao: String {
        switch (conferida, origem, motivo) {
        case (.emDia, _, _): return String(localized: "Em dia")
        case (.haVersaoNova, _, _): return String(localized: "Há versão nova")
        case (.atrasado, .claude, _): return String(localized: "Atrasado: rode \("claude update") no Terminal")
        case (.atrasado, .grok, _): return String(localized: "Atrasado: rode \("grok update") no Terminal")
        case (.atrasado, _, _): return String(localized: "Atrasado: atualize pelo app")
        case (.soAviso, _, .tap): return String(localized: "Só aviso: fórmula de outro repositório do Homebrew")
        case (.soAviso, _, _): return String(localized: "Só aviso: instalação que o TuttiDash não reconhece")
        case (.semDado, _, _): return String(localized: "Sem dado")
        }
    }

    /// Há o que a pessoa fazer.
    public var pedeAtencao: Bool { conferida == .haVersaoNova || conferida == .atrasado }

    /// A situação, só quando os outros campos a sustentam. Combinação que o verificador nunca grava é «Sem dado».
    private var conferida: Situacao {
        let comparou = instalada != nil && disponivel != nil
        switch (situacao, origem) {
        case (.emDia, .claude), (.emDia, .grok), (.emDia, .homebrew), (.emDia, .npm), (.emDia, .app),
             (.haVersaoNova, .homebrew), (.haVersaoNova, .npm),
             (.atrasado, .claude), (.atrasado, .grok), (.atrasado, .app):
            return comparou ? situacao : .semDado
        case (.soAviso, .outra):
            return motivo == .nenhum ? .semDado : .soAviso
        default:
            return .semDado
        }
    }

    private static func rotulo(_ origem: Origem) -> String {
        switch origem {
        case .claude, .grok: return String(localized: "Instalador próprio")
        case .homebrew: return "Homebrew"
        case .npm: return "npm"
        case .app: return "App"
        case .outra: return String(localized: "Outra origem")
        }
    }
}

extension VersaoCLI {
    /// Um campo fora do formato invalida a entrada inteira.
    init?(bruto: Any) {
        guard let d = bruto as? [String: Any],
              let origem = (d["origem"] as? String).flatMap(Origem.init(rawValue:)),
              let situacao = (d["situacao"] as? String).flatMap(Situacao.init(rawValue:)),
              let motivo = (d["motivo"] as? String).flatMap(Motivo.init(rawValue:)),
              let instalada = Self.opcional(d["instalada"], Self.versao),
              let disponivel = Self.opcional(d["disponivel"], Self.versao),
              let disponivelEm = Self.opcional(d["disponivel_em"], Self.data),
              (disponivel == nil) == (disponivelEm == nil) else { return nil }
        self.init(origem: origem, instalada: instalada, disponivel: disponivel, disponivelEm: disponivelEm,
                  situacao: situacao, motivo: motivo)
    }

    /// `.some(nil)` = campo vazio, que é válido; `nil` = campo com valor fora do formato.
    private static func opcional<T>(_ v: Any?, _ ler: (String) -> T?) -> T?? {
        guard let v, !(v is NSNull) else { return .some(nil) }
        guard let lido = (v as? String).flatMap(ler) else { return nil }
        return .some(lido)
    }

    private static func versao(_ s: String) -> String? {
        s.range(of: #"\A[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(-rc\.[0-9]{1,9})?\z"#, options: .regularExpression) == nil ? nil : s
    }

    private static func data(_ s: String) -> Date? {
        guard s.range(of: #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\z"#,
                      options: .regularExpression) != nil else { return nil }
        return Datas.lerISO8601(s)
    }
}

public enum VersoesCLI {
    static let arquivo = "versoes-clis.json"
    private static let schema = 1
    private static let teto = 1 << 20

    /// `{executável: versões}` do arquivo do verificador. Vazio = nunca rodou ou o arquivo não serve.
    /// `pasta` é a de estado das lanes. Só lê; quem escreve é o verificador.
    public static func ler(pasta: URL) -> [String: VersaoCLI] {
        guard let dados = conteudo(pasta.appendingPathComponent(arquivo)), let doc = JV.objeto(dados),
              JV.inteiro(doc["schema"]) == schema, let clis = doc["clis"] as? [String: Any] else { return [:] }
        return clis.mapValues { VersaoCLI(bruto: $0) ?? .semDado }
    }

    /// Arquivo comum de até 1 MB. O_NONBLOCK: um FIFO plantado no lugar prenderia a tela.
    private static func conteudo(_ url: URL) -> Data? {
        let fd = open(url.path, O_RDONLY | O_NONBLOCK)
        guard fd >= 0 else { return nil }
        let fh = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        var st = Darwin.stat()
        guard fstat(fd, &st) == 0, (st.st_mode & S_IFMT) == S_IFREG,
              let dados = try? fh.read(upToCount: teto + 1), dados.count <= teto else { return nil }
        return dados
    }
}
