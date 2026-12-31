import AppKit
import SwiftUI
import GastoCore

/// Ferramentas e logins (FRA-570): o que falta, com Instalar e Entrar. Os botões abrem o Terminal
/// com o comando oficial; a tela confere de novo quando o app volta a ficar ativo.
/// As versões dos CLIs vêm do arquivo do verificador. Só o clique em Ajustes consulta a internet.
@MainActor
final class EstadoFerramentas: ObservableObject {
    @Published var lista: [Ferramenta] = []
    @Published var conferindo = false
    @Published var erro: String?
    @Published var versoes: [String: VersaoCLI] = [:]
    @Published var consultando = false
    /// Resultado do último clique que pede explicação. Sai no próximo.
    @Published var avisoVersoes: String?

    private let ferramentas: () -> [Ferramenta]
    private let conferirNoMac: @Sendable ([Ferramenta]) -> [Ferramenta]
    private let lerVersoes: () -> [String: VersaoCLI]
    private let consulta: ConsultaVersoesCLI

    init(ferramentas: @escaping () -> [Ferramenta] = {
             Ferramentas.base() + Ferramentas.agentes(CatalogoAgentes.carregar())
         },
         conferir: @escaping @Sendable ([Ferramenta]) -> [Ferramenta] = { Ferramentas.conferir($0) },
         versoes: @escaping () -> [String: VersaoCLI] = {
             VersoesCLI.ler(pasta: FileManager.default.homeDirectoryForCurrentUser
                 .appendingPathComponent(Legado.estadoLanes))
         },
         consulta: ConsultaVersoesCLI = ConsultaVersoesCLI()) {
        self.ferramentas = ferramentas
        self.conferirNoMac = conferir
        self.lerVersoes = versoes
        self.consulta = consulta
    }

    var temBrew: Bool { lista.first { $0.id == "brew" }?.encontrada != nil }

    /// Só leitura local: instalação, login e o arquivo de versões.
    func conferir() {
        versoes = lerVersoes()
        guard !conferindo else { return }
        conferindo = true
        let todas = ferramentas(), conferirNoMac = self.conferirNoMac
        Task.detached(priority: .userInitiated) {
            let r = conferirNoMac(todas)
            await MainActor.run { self.lista = r; self.conferindo = false }
        }
    }

    /// O clique em «Conferir de novo» de Ajustes. A conferência local não espera a rede.
    func conferirNaInternet() {
        conferir()
        guard !consultando else { return }
        consultando = true
        avisoVersoes = nil
        Task {
            let r = await consulta.pedir(.clique)
            versoes = lerVersoes()
            avisoVersoes = r?.aviso
            consultando = false
        }
    }

    func instalar(_ f: Ferramenta) {
        if f.precisaBrew && !temBrew {
            erro = String(localized: "Instale o Homebrew primeiro (primeira linha da lista).")
            return
        }
        abrir(f, titulo: String(localized: "Instalar \(f.nome)"), comando: f.instalar, dica: "")
    }

    func entrar(_ f: Ferramenta) {
        abrir(f, titulo: String(localized: "Entrar no \(f.nome)"), comando: f.entrar, dica: f.dicaEntrar)
    }

    private func abrir(_ f: Ferramenta, titulo: String, comando: String, dica: String) {
        erro = Ferramentas.abrirNoTerminal(id: f.id, titulo: titulo, comando: comando, dica: dica, docs: f.docs)
            ? nil : String(localized: "Não consegui abrir o Terminal. O comando é: \(comando)")
    }
}

struct SecaoFerramentas: View {
    @StateObject private var estado: EstadoFerramentas
    /// Dentro de Ajustes o cabeçalho do grupo já diz «Ferramentas e logins»: aqui ficam só as linhas.
    /// As versões aparecem só aqui: na primeira abertura todas seriam «Sem dado».
    private let embutido: Bool

    init(embutido: Bool = false, estado: @autoclosure @escaping @MainActor () -> EstadoFerramentas = EstadoFerramentas()) {
        _estado = StateObject(wrappedValue: estado())
        self.embutido = embutido
    }

    var body: some View {
        Group {
            if embutido {
                conteudo
                textoRodape(String(localized: "As versões são conferidas a cada 6 horas com a operação ligada, ou quando você clica em Conferir de novo."))
                rodape
            } else {
                Section {
                    conteudo
                } header: {
                    Text(String(localized: "Ferramentas e logins"))
                } footer: {
                    rodape
                }
            }
        }
        .onAppear { estado.conferir() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            estado.conferir()
        }
    }

    @ViewBuilder
    private var conteudo: some View {
        if let e = estado.erro {
            Text(e).font(.caption).foregroundStyle(.red).textSelection(.enabled)
        }
        ForEach(estado.lista) { f in
            LinhaFerramenta(f: f, versao: versao(f), estado: estado)
        }
        if let a = estado.avisoVersoes {
            Label(a, systemImage: "exclamationmark.triangle.fill")
                .font(.caption).foregroundStyle(.orange)
                .fixedSize(horizontal: false, vertical: true)
        }
        HStack {
            if estado.conferindo || estado.consultando { ProgressView().controlSize(.small) }
            if estado.consultando {
                Text(String(localized: "Consultando versões…")).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Button(String(localized: "Conferir de novo")) {
                if embutido { estado.conferirNaInternet() } else { estado.conferir() }
            }
            .disabled(estado.conferindo || estado.consultando)
        }
    }

    /// nil = a linha não mostra versões.
    private func versao(_ f: Ferramenta) -> VersaoCLI? {
        guard embutido, f.mostraVersao, f.encontrada != nil else { return nil }
        return estado.versoes[f.executavel] ?? .semDado
    }

    private var rodape: some View {
        textoRodape(String(localized: "Instalar e Entrar abrem o Terminal com o comando oficial. Ele mostra o comando e só roda depois do Enter. Para os agentes, Entrar abre o CLI: na primeira vez ele pede o login."))
    }

    private func textoRodape(_ texto: String) -> some View {
        Text(texto)
            .fontePainel(11.5).foregroundStyle(PV.mudo)
            .fixedSize(horizontal: false, vertical: true)
    }
}

private struct LinhaFerramenta: View {
    let f: Ferramenta
    let versao: VersaoCLI?
    @ObservedObject var estado: EstadoFerramentas

    private var icone: (String, Color) {
        if f.encontrada == nil { return f.opcional ? ("circle.dashed", .secondary) : ("exclamationmark.triangle.fill", .orange) }
        if f.conectada == false { return ("person.crop.circle.badge.exclamationmark", .orange) }
        return ("checkmark.circle.fill", .green)
    }

    private var situacao: String {
        if f.encontrada == nil { return f.opcional ? String(localized: "Opcional, não instalado") : String(localized: "Não instalado") }
        if f.conectada == false { return String(localized: "Instalado, falta entrar") }
        if f.conectada == true { return String(localized: "Instalado e conectado") }
        return String(localized: "Instalado")
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: icone.0).foregroundStyle(icone.1)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(f.nome).bold()
                    Text(situacao).font(.caption).foregroundStyle(.secondary)
                }
                Text(f.paraQue).font(.caption).foregroundStyle(.secondary)
                if let versao { LinhaVersao(v: versao) }
            }
            Spacer()
            if let d = f.docs {
                Link(destination: d) { Image(systemName: "book") }
                    .help(String(localized: "Documentação oficial"))
            }
            if f.encontrada == nil {
                Button(String(localized: "Instalar")) { estado.instalar(f) }
                    .disabled(f.precisaBrew && !estado.temBrew)
                    .help(f.precisaBrew && !estado.temBrew ? String(localized: "Precisa do Homebrew") : f.instalar)
            } else if !f.entrar.isEmpty {
                Button(f.conectada == true ? String(localized: "Entrar de novo") : String(localized: "Entrar")) { estado.entrar(f) }
                    .help(f.entrar)
            }
        }
    }
}

/// Origem, versões e situação de um CLI. O VoiceOver lê as duas linhas de uma vez.
private struct LinhaVersao: View {
    let v: VersaoCLI

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(v.linha()).foregroundStyle(.secondary)
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                if v.pedeAtencao {
                    Image(systemName: "arrow.up.circle.fill").foregroundStyle(.orange).accessibilityHidden(true)
                }
                Text(v.textoSituacao).foregroundStyle(v.pedeAtencao ? Color.orange : Color.secondary)
            }
        }
        .font(.caption)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}
