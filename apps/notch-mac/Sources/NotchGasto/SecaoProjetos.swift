import AppKit
import SwiftUI
import GastoCore

/// Uma linha do cadastro (FRA-579): o que está gravado e o rascunho que a pessoa edita.
/// O `id` é local e estável, para a linha não perder o estado quando o projeto do Linear muda.
struct LinhaCadastro: Identifiable {
    let id = UUID()
    var salvo: ProjetoCadastro?
    var rascunho: ProjetoCadastro
    var aberto = false
    var nova: Bool { salvo == nil }
    var mudou: Bool { salvo != rascunho }
}

/// Cadastro de projetos que as lanes enxergam: cada projeto liga um projeto do Linear a um
/// repositório do GitHub e à pasta neste Mac. Grava pelo `ModeloAjustes`, que mescla no
/// config sem apagar as outras chaves.
@MainActor
final class EstadoProjetos: ObservableObject {
    let modelo: ModeloAjustes
    let servico: ServicoLinear
    let tokens: TokenLinear
    /// Criação de projeto no Linear sem sair do TuttiDash.
    struct CriacaoProjeto: Identifiable {
        let id = UUID()
        var linhaID: UUID
    }
    @Published var criacao: CriacaoProjeto?
    @Published var times: [ItemLinear] = []
    @Published var avisoTimes: String?
    @Published var carregandoTimes = false
    @Published var criandoProjeto = false
    /// Quantas cargas de lista estão em voo: o `Atualizar lista` não pode ser engolido pelo `.task`.
    private var cargas = 0
    @Published var linhas: [LinhaCadastro]
    @Published var erro: String?
    @Published var aviso: String?
    @Published var projetosLinear: [ProjetoLinear] = []
    @Published var repos: [String] = []
    @Published var avisoLinear: String?
    @Published var avisoGitHub: String?
    @Published var carregandoListas = false
    @Published var clonando: UUID?
    /// FRA-620: se o repositório de cada projeto tem o check `prova-remota`, por id do Linear.
    @Published var provaRemota: [String: ProvaRemotaProjeto.Estado] = [:]
    @Published var instalandoProva: String?
    @Published var avisoProva: [String: String] = [:]
    /// PRD do norte: se o projeto tem norte e se o cadastro aponta para ele, por id do Linear.
    @Published var norte: [String: NorteProjeto.Estado] = [:]
    /// Projeto com o wizard do norte aberto.
    @Published var wizardNorte: ProjetoCadastro?
    @Published var conferindoNorte = false

    init(modelo: ModeloAjustes, servico: ServicoLinear = ServicoLinear(), tokens: TokenLinear = TokenLinear()) {
        self.modelo = modelo
        self.servico = servico
        self.tokens = tokens
        linhas = ProjetosConfig.ler(modelo.dados).map { LinhaCadastro(salvo: $0, rascunho: $0) }
    }

    /// Projetos gravados, na ordem da lista.
    var projetos: [ProjetoCadastro] { linhas.compactMap(\.salvo) }
    var temNova: Bool { linhas.contains(where: \.nova) }

    func indice(_ id: UUID) -> Int? { linhas.firstIndex { $0.id == id } }

    /// Grava a lista e devolve às linhas o que ficou no arquivo (o padrão é um só).
    @discardableResult
    private func gravar(_ lista: [ProjetoCadastro], aviso texto: String? = nil, salvando: UUID? = nil) -> Bool {
        do {
            try modelo.definirProjetos(lista)
        } catch {
            erro = String(localized: "Não foi possível gravar: \(error.localizedDescription)")
            return false
        }
        let lidos = ProjetosConfig.ler(modelo.dados)
        var novas: [LinhaCadastro] = []
        for p in lidos {
            if var l = linhas.first(where: { $0.salvo?.projetoID == p.projetoID || $0.rascunho.projetoID == p.projetoID }) {
                let editando = l.mudou && l.salvo != nil && l.id != salvando
                l.salvo = p
                if !editando { l.rascunho = p }
                novas.append(l)
            } else {
                novas.append(LinhaCadastro(salvo: p, rascunho: p))
            }
        }
        novas += linhas.filter { l in l.nova && !lidos.contains { p in p.projetoID == l.rascunho.projetoID } }
        linhas = novas
        erro = nil
        aviso = texto ?? String(localized: "Salvo. As lanes usam isso a partir do próximo ciclo (até 60 s).")
        return true
    }

    /// Confere o norte de cada projeto gravado, fora da thread da interface.
    func conferirNorte(buscar: Bool = true) async {
        let lista = projetos
        let home = modelo.home
        conferindoNorte = true
        defer { conferindoNorte = false }
        let achados = await Task.detached {
            Dictionary(lista.map { ($0.projetoID, NorteProjeto.estado($0, home: home, buscar: buscar)) }, uniquingKeysWith: { a, _ in a })
        }.value
        norte = achados
    }

    /// O cadastro passa a apontar para o norte: a partir daí ele entra no freio de caminho protegido.
    func definirNorte(_ projetoID: String) {
        var lista = projetos
        guard let j = lista.firstIndex(where: { $0.projetoID == projetoID }) else { return }
        lista[j].norte = NorteRascunho.caminhoPadrao
        gravar(lista, aviso: String(localized: "\(lista[j].nome): o norte entrou no freio; nenhuma lane edita \(NorteRascunho.caminhoPadrao)."))
        Task { await conferirNorte(buscar: false) }
    }

    /// Confere a prova remota de cada projeto gravado, fora da thread da interface.
    func conferirProvaRemota() async {
        let lista = projetos.map { ($0.projetoID, $0.repo) }
        let home = modelo.home
        let achados = await Task.detached {
            Dictionary(lista.map { ($0.0, ProvaRemotaProjeto.estado(repo: $0.1, home: home)) },
                       uniquingKeysWith: { a, _ in a })
        }.value
        provaRemota = achados
    }

    /// Só no clique: o instalador do bundle gera a prova no projeto e abre o PR no repositório dele.
    func instalarProvaRemota(_ projetoID: String) async {
        guard let cmd = ProvaRemotaProjeto.comandoInstalar(projetoID: projetoID) else {
            avisoProva[projetoID] = String(localized: "O instalador não está no app. Reinstale o TuttiDash.")
            return
        }
        instalandoProva = projetoID
        defer { instalandoProva = nil }
        let r = await Task.detached {
            Subprocesso.rodar(cmd[0], Array(cmd.dropFirst()), ambiente: ProvaRemotaProjeto.ambiente)
        }.value
        let texto = r.texto.trimmingCharacters(in: .whitespacesAndNewlines)
        avisoProva[projetoID] = r.codigo == 0
            ? String(localized: "PR aberto no repositório do projeto. A prova vale depois do merge: \(texto)")
            : (texto.isEmpty ? String(localized: "A instalação falhou (código \(r.codigo)).") : texto)
    }

    /// Carrega as duas listas fora da thread da interface. `forcar` é o botão «Atualizar lista»:
    /// ele relê o Linear mesmo que uma carga esteja em voo (o `.task` não é bloqueado por ele).
    func carregarListas(forcar: Bool = false) async {
        if cargas > 0 && !forcar { return }
        cargas += 1
        carregandoListas = true
        defer {
            cargas -= 1
            carregandoListas = cargas > 0
        }
        let tokens = self.tokens, servico = self.servico
        if let t = await Task.detached(operation: { tokens.ler() }).value {
            do {
                projetosLinear = try await servico.projetos(token: t)
                avisoLinear = projetosLinear.isEmpty ? String(localized: "Nenhum projeto no seu Linear.") : nil
            } catch {
                avisoLinear = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            }
        } else {
            avisoLinear = String(localized: "Conecte o Linear (Ajustes › Contas › Linear) para escolher o projeto.")
        }
        switch await Task.detached(operation: { RepositorioGitHub.listar() }).value {
        case .success(let lista):
            repos = lista
            avisoGitHub = lista.isEmpty ? String(localized: "Nenhum repositório na sua conta do GitHub.") : nil
        case .failure(let e):
            avisoGitHub = e.errorDescription
        }
    }

    // MARK: - Criar projeto no Linear

    /// Abre a folha de criação e traz os times (uma vez só).
    func prepararCriacao(_ linhaID: UUID) async {
        criacao = CriacaoProjeto(linhaID: linhaID)
        if times.isEmpty { await carregarTimes() }
    }

    /// Times do workspace. Sem token, o motivo aparece dentro da folha.
    func carregarTimes() async {
        guard !carregandoTimes else { return }
        carregandoTimes = true
        defer { carregandoTimes = false }
        let tokens = self.tokens, servico = self.servico
        guard let t = await Task.detached(operation: { tokens.ler() }).value else {
            times = []
            avisoTimes = String(localized: "Conecte o Linear (Ajustes › Contas › Linear) para criar o projeto.")
            return
        }
        do {
            times = try await servico.times(token: t)
            avisoTimes = times.isEmpty ? String(localized: "Nenhum time no seu Linear.") : nil
        } catch {
            times = []
            avisoTimes = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
        }
    }

    /// Cria no Linear, relê a lista e já escolhe o projeto na linha. Devolve o motivo do erro (nil = criou).
    func criarProjeto(nome: String, timeID: String, linhaID: UUID) async -> String? {
        guard !criandoProjeto else { return nil }
        criandoProjeto = true
        defer { criandoProjeto = false }
        let tokens = self.tokens, servico = self.servico
        guard let t = await Task.detached(operation: { tokens.ler() }).value else {
            return String(localized: "Conecte o Linear (Ajustes › Contas › Linear) para criar o projeto.")
        }
        do {
            let novo = try await servico.criarProjeto(nome: nome, timeID: timeID, token: t)
            await carregarListas(forcar: true)
            escolherLinear(novo, linhaID)
            criacao = nil
            erro = nil
            aviso = String(localized: "Projeto \(novo.nome) criado no Linear. Agora escolha o repositório do GitHub e a pasta.")
            return nil
        } catch {
            return (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
        }
    }

    // MARK: - Linhas

    func adicionar() {
        if let i = linhas.firstIndex(where: \.nova) { linhas[i].aberto = true; return }
        linhas.append(LinhaCadastro(salvo: nil, rascunho: ProjetosConfig.novo(existentes: projetos), aberto: true))
        erro = nil; aviso = nil
    }

    func alternarAberto(_ id: UUID) {
        guard let i = indice(id) else { return }
        linhas[i].aberto.toggle()
    }

    /// Abre o formulário da linha no popup (a página Projetos edita assim) sem
    /// alternar: chamar de novo com o editor aberto não fecha.
    func abrirEditor(_ id: UUID) {
        guard let i = indice(id) else { return }
        linhas[i].aberto = true
    }

    func cancelar(_ id: UUID) {
        guard let i = indice(id) else { return }
        if let s = linhas[i].salvo {
            linhas[i].rascunho = s
            linhas[i].aberto = false
        } else {
            linhas.remove(at: i)
        }
        erro = nil
    }

    /// Motivo para não salvar a linha (nil = pode salvar).
    func problema(_ l: LinhaCadastro) -> String? {
        if let m = l.rascunho.problema() { return m }
        let outro = linhas.contains { $0.id != l.id && $0.salvo?.projetoID == l.rascunho.projetoID }
        return outro ? String(localized: "Esse projeto do Linear já está no cadastro.") : nil
    }

    func salvar(_ id: UUID) {
        guard let i = indice(id) else { return }
        let l = linhas[i]
        if let m = problema(l) { erro = m; return }
        var lista = projetos
        if let s = l.salvo, let j = lista.firstIndex(where: { $0.projetoID == s.projetoID }) {
            lista[j] = l.rascunho
        } else {
            lista.append(l.rascunho)
        }
        if gravar(lista, salvando: l.id), let k = indice(l.id) {
            linhas[k].aberto = false
        }
    }

    func remover(_ id: UUID) {
        guard let i = indice(id) else { return }
        guard let s = linhas[i].salvo else { linhas.remove(at: i); return }
        linhas.remove(at: i)
        gravar(projetos, aviso: String(localized: "\(s.nome) saiu do cadastro. Nada mudou no Linear nem no GitHub."))
    }

    func alternarAtivo(_ id: UUID, _ ativo: Bool) {
        guard let i = indice(id), let s = linhas[i].salvo else { return }
        var lista = projetos
        guard let j = lista.firstIndex(where: { $0.projetoID == s.projetoID }) else { return }
        lista[j].ativo = ativo
        gravar(lista, aviso: ativo ? String(localized: "\(s.nome) ligado.") : String(localized: "\(s.nome) desligado: as lanes não pegam cards dele."))
    }

    func tornarPrincipal(_ id: UUID) {
        guard let i = indice(id), let s = linhas[i].salvo else { return }
        let lista = projetos.map { p -> ProjetoCadastro in var p = p; p.padrao = p.projetoID == s.projetoID; return p }
        gravar(lista, aviso: String(localized: "\(s.nome) é o principal: as lanes trabalham nele."))
    }

    func mover(_ id: UUID, _ delta: Int) {
        guard let i = indice(id), linhas.indices.contains(i + delta) else { return }
        linhas.swapAt(i, i + delta)
        gravar(projetos, aviso: String(localized: "Ordem salva."))
    }

    // MARK: - Campos do rascunho

    func escolherLinear(_ p: ProjetoLinear, _ id: UUID) {
        guard let i = indice(id) else { return }
        let nomeAntigo = projetosLinear.first { $0.id == linhas[i].rascunho.projetoID }?.nome
        let nome = linhas[i].rascunho.nome
        linhas[i].rascunho.projetoID = p.id
        if nome.isEmpty || nome == nomeAntigo || UUID(uuidString: nome) != nil { linhas[i].rascunho.nome = p.nome }
    }

    func escolherGitHub(_ repo: String, _ id: UUID) {
        guard let i = indice(id) else { return }
        linhas[i].rascunho.github = repo
        if let pasta = RepositorioGitHub.pastaLocal(para: repo, raizes: RepositorioGitHub.raizesPadrao(home: modelo.home)) {
            definirPasta(pasta, i)
        }
    }

    func escolherPasta(_ id: UUID) {
        guard let i = indice(id) else { return }
        let painel = NSOpenPanel()
        painel.canChooseDirectories = true
        painel.canChooseFiles = false
        painel.allowsMultipleSelection = false
        painel.prompt = String(localized: "Escolher")
        painel.message = String(localized: "Escolha a pasta do projeto (o clone do repositório).")
        let atual = (linhas[i].rascunho.repo as NSString).expandingTildeInPath
        painel.directoryURL = URL(fileURLWithPath: atual.isEmpty ? modelo.home.appendingPathComponent("Developer").path : atual)
        if painel.runModal() == .OK, let url = painel.url { definirPasta(url, i) }
    }

    /// Pasta escolhida: guarda com `~` e, num projeto novo sem prova escolhida, sugere a prova.
    private func definirPasta(_ pasta: URL, _ i: Int) {
        linhas[i].rascunho.repo = Self.comTil(pasta, home: modelo.home)
        let prova = linhas[i].rascunho.prova.trimmingCharacters(in: .whitespaces)
        if linhas[i].nova, prova.isEmpty || prova == SugestaoProva.padrao,
           let primeira = SugestaoProva.para(pasta: pasta).first {
            linhas[i].rascunho.prova = primeira.comando
        }
    }

    func sugestoes(_ l: LinhaCadastro) -> [SugestaoProva.Item] {
        let caminho = (l.rascunho.repo as NSString).expandingTildeInPath
        return caminho.isEmpty ? [] : SugestaoProva.para(pasta: URL(fileURLWithPath: caminho))
    }

    /// Só no clique: `gh repo clone` em `~/Developer/<repo>`.
    func clonar(_ id: UUID) async {
        guard let i = indice(id) else { return }
        let repo = linhas[i].rascunho.github
        guard let destino = RepositorioGitHub.destinoDoClone(repo, home: modelo.home) else { return }
        clonando = id
        defer { clonando = nil }
        switch await Task.detached(operation: { RepositorioGitHub.clonar(repo, em: destino) }).value {
        case .success(let pasta):
            if let k = indice(id) { definirPasta(pasta, k) }
            erro = nil
        case .failure(let e):
            erro = e.errorDescription
        }
    }

    static func comTil(_ pasta: URL, home: URL) -> String {
        let h = home.path.hasSuffix("/") ? String(home.path.dropLast()) : home.path
        return pasta.path.hasPrefix(h + "/") ? "~" + pasta.path.dropFirst(h.count) : pasta.path
    }

    /// `origin` da pasta, já em `dono/repo`. nil = a pasta não é um clone.
    func origemDaPasta(_ p: ProjetoCadastro) -> String? {
        let caminho = (p.repo as NSString).expandingTildeInPath
        guard !caminho.isEmpty else { return nil }
        return RepositorioGitHub.origem(da: URL(fileURLWithPath: caminho)).flatMap(RepositorioGitHub.normalizar)
    }
}

struct SecaoProjetos: View {
    /// @StateObject: a página de Ajustes se redesenha a cada poucos segundos e não pode
    /// recriar o estado (perdia as listas e o que estava sendo digitado).
    @StateObject var estado: EstadoProjetos
    /// Embutido nos Ajustes: o título vem do grupo, não de outro Section.
    var embutido = false
    /// Cadastro novo abre num popup; a lista só mostra o que já foi salvo.
    @State private var novoPopup: PopupProjeto?

    init(estado: @autoclosure @escaping () -> EstadoProjetos, embutido: Bool = false) {
        _estado = StateObject(wrappedValue: estado())
        self.embutido = embutido
    }

    var body: some View {
        Group {
            if embutido {
                VStack(alignment: .leading, spacing: 8) {
                    conteudo
                    rodape
                }
            } else {
                Section {
                    conteudo
                } footer: {
                    rodape
                }
            }
        }
        .task {
            await estado.carregarListas()
            await estado.conferirProvaRemota()
            await estado.conferirNorte()
        }
        .sheet(item: $estado.wizardNorte) { p in
            WizardNorteSheet(estado: EstadoWizardNorte(projeto: p, projetos: estado.projetos, aoGravar: { [estado] in
                estado.definirNorte(p.projetoID)
            }))
        }
        .sheet(item: $estado.criacao) { c in
            CriarProjetoSheet(estado: estado, linhaID: c.linhaID, timeSugerido: timeDoRascunho(c.linhaID))
        }
        .sheet(item: $novoPopup, onDismiss: {
            if let n = novoPopup, let i = estado.indice(n.id), estado.linhas[i].nova {
                estado.cancelar(n.id)
            }
        }) { n in
            if let i = estado.indice(n.id) {
                EditorProjetoPopup(linha: $estado.linhas[i], estado: estado,
                                   fechar: { novoPopup = nil },
                                   cancelar: {
                                       estado.cancelar(n.id)
                                       novoPopup = nil
                                   })
            }
        }
    }

    /// Time do projeto já escolhido na linha (vazio se ainda não há projeto).
    private func timeDoRascunho(_ id: UUID) -> String {
        guard let l = estado.linhas.first(where: { $0.id == id }) else { return "" }
        return estado.projetosLinear.first { $0.id == l.rascunho.projetoID }?.timeID ?? ""
    }

    @ViewBuilder
    private var conteudo: some View {
        if let e = estado.erro {
            Label(e, systemImage: "exclamationmark.triangle.fill").font(.caption).foregroundStyle(.red)
        } else if let a = estado.aviso {
            Label(a, systemImage: "checkmark.circle").font(.caption).foregroundStyle(.secondary)
        }
        resumoGeral
        Button {
            estado.adicionar()
            if let nova = estado.linhas.last(where: \.nova) {
                novoPopup = PopupProjeto(id: nova.id)
            }
        } label: {
            Label(String(localized: "Adicionar projeto"), systemImage: "plus")
        }
        .buttonStyle(.borderedProminent)
        .disabled(estado.temNova)
        if estado.linhas.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text(String(localized: "Nenhum projeto ainda.")).font(.callout.weight(.medium))
                Text(String(localized: "Adicione o primeiro: escolha o projeto do Linear e o repositório do GitHub em que as lanes vão trabalhar."))
                    .font(.callout).foregroundStyle(.secondary)
            }
            .padding(.vertical, 6)
        }
        let visiveis = estado.linhas.indices.filter { !estado.linhas[$0].nova }
        VStack(spacing: 0) {
            ForEach(visiveis, id: \.self) { i in
                if i != visiveis.first { Divider().overlay(PV.divisor) }
                LinhaProjeto(linha: $estado.linhas[i], estado: estado)
            }
        }
    }

    /// Resumo enxuto no topo: quantos projetos, quantos ligados, o principal e as classes
    /// de instalação presentes. O botão de adicionar fica aqui, não no fim da lista.
    private var resumoGeral: some View {
        let projetos = estado.projetos
        let ativos = projetos.filter(\.ativo).count
        let principal = ProjetosConfig.padrao(projetos)?.nome
        let classes = Set(projetos.map { $0.instalacao.classe.rotulo }).sorted()
        return HStack(spacing: 10) {
            Label("\(projetos.count) cadastrados", systemImage: "square.grid.2x2")
            Label("\(ativos) ligados", systemImage: "checkmark.circle")
            if let principal {
                Label(principal, systemImage: "star.fill")
            }
            if !classes.isEmpty {
                Text(classes.joined(separator: " · ")).lineLimit(1)
            }
            Spacer(minLength: 6)
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .padding(.vertical, 4)
    }

    private var rodape: some View {
        Text(String(localized: "As lanes pegam cards só de projetos ligados. Com mais de um ligado, vale o principal; os outros esperam a vez."))
            .fontePainel(11.5).foregroundStyle(PV.mudo)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// Uma linha da lista e, aberta, o formulário dela. Cada campo é uma linha do Form, para o
/// rótulo ficar à esquerda e o valor à direita (sem rótulo repetido dentro da caixa).
private struct LinhaProjeto: View {
    @Binding var linha: LinhaCadastro
    @ObservedObject var estado: EstadoProjetos
    /// No popup, quem fecha é a folha; na lista, nil usa o comportamento normal.
    var aoSalvar: (() -> Void)? = nil
    var aoCancelar: (() -> Void)? = nil
    /// O popup já tem título próprio; não repete o cabeçalho de linha.
    var mostrarCabecalho = true
    @State private var confirmarRemocao = false

    private var p: ProjetoCadastro { linha.rascunho }
    private var principal: Bool {
        guard let s = linha.salvo, ProjetosConfig.mostrarPrincipal(estado.projetos) else { return false }
        return ProjetosConfig.padrao(estado.projetos)?.projetoID == s.projetoID
    }
    private var posicao: Int { estado.indice(linha.id) ?? 0 }

    var body: some View {
        if mostrarCabecalho { cabecalho }
        if linha.aberto { formulario }
    }

    // MARK: Cabeçalho

    private var cabecalho: some View {
        HStack(spacing: 10) {
            Image(systemName: linha.aberto ? "chevron.down" : "chevron.right")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(.secondary)
                .frame(width: 10)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(linha.nova ? String(localized: "Projeto novo") : (linha.salvo?.nome ?? p.nome))
                        .font(.body.weight(.medium))
                    if principal { Selo(texto: String(localized: "Principal"), cor: .accentColor) }
                    if let s = linha.salvo, !s.ativo { Selo(texto: String(localized: "Desligado"), cor: .secondary) }
                    if linha.mudou && !linha.nova { Selo(texto: String(localized: "Não salvo"), cor: .orange) }
                }
                Text(resumo).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
            }
            .contentShape(Rectangle())
            Spacer()
            if let s = linha.salvo {
                Toggle(String(localized: "Ligado"), isOn: Binding(get: { s.ativo }, set: { estado.alternarAtivo(linha.id, $0) }))
                    .toggleStyle(.switch).controlSize(.small).labelsHidden()
                    .help(String(localized: "Ligado: as lanes podem pegar cards deste projeto."))
            }
            Menu {
                Button(linha.aberto ? String(localized: "Fechar") : String(localized: "Editar")) { estado.alternarAberto(linha.id) }
                if let s = linha.salvo, s.ativo, ProjetosConfig.mostrarPrincipal(estado.projetos), !principal {
                    Button(String(localized: "Tornar principal")) { estado.tornarPrincipal(linha.id) }
                }
                if !linha.nova && estado.projetos.count > 1 {
                    Button(String(localized: "Mover para cima")) { estado.mover(linha.id, -1) }.disabled(posicao == 0)
                    Button(String(localized: "Mover para baixo")) { estado.mover(linha.id, 1) }
                        .disabled(posicao >= estado.projetos.count - 1)
                }
                Divider()
                Button(linha.nova ? String(localized: "Descartar") : String(localized: "Remover…"), role: .destructive) {
                    if linha.nova { estado.cancelar(linha.id) } else { confirmarRemocao = true }
                }
            } label: {
                Image(systemName: "ellipsis.circle")
            }
            .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            .help(String(localized: "Mais ações"))
        }
        .contentShape(Rectangle())
        .onTapGesture { estado.alternarAberto(linha.id) }
        .confirmationDialog(String(localized: "Remover \(linha.salvo?.nome ?? "") do cadastro?"), isPresented: $confirmarRemocao) {
            Button(String(localized: "Remover"), role: .destructive) { estado.remover(linha.id) }
        } message: {
            Text(String(localized: "As lanes deixam de pegar cards deste projeto. Nada muda no Linear, no GitHub nem na pasta."))
        }
    }

    private var resumo: String {
        let lin = estado.projetosLinear.first { $0.id == p.projetoID }?.rotulo
            ?? (p.projetoID.isEmpty ? String(localized: "Linear: escolha o projeto") : String(localized: "Linear: projeto escolhido"))
        let gh = p.github.isEmpty ? String(localized: "GitHub: escolha o repositório") : p.github
        let pasta = p.repo.isEmpty ? String(localized: "sem pasta") : p.repo
        return [lin, gh, pasta, p.instalacao.classe.rotulo].joined(separator: " · ")
    }

    // MARK: Formulário

    @ViewBuilder private var formulario: some View {
        campoLinear
        campoGitHub
        campoPasta
        TextField(String(localized: "Nome"), text: $linha.rascunho.nome, prompt: Text(String(localized: "Como aparece no TuttiDash")))
        campoProva
        campoBancada
        campoProvaRemota
        campoNorte
        campoInstalacao
        DisclosureGroup(String(localized: "Avançado")) {
            TextField(String(localized: "Pasta dos worktrees"), text: $linha.rascunho.worktrees,
                      prompt: Text(p.repo.isEmpty ? String(localized: "vazio = <pasta>-worktrees") : p.worktreesEfetivo))
            Stepper(value: $linha.rascunho.provaTentativas, in: 1...5) {
                Text(String(localized: "Tentativas da prova: \(p.provaTentativas)"))
            }
            Stepper(value: $linha.rascunho.prioridade, in: 0...9) {
                Text(String(localized: "Prioridade na agenda: \(p.prioridade)"))
            }
            .help(String(localized: "Maior primeiro. Sem agenda multi-projeto, é só informativo."))
            Stepper(value: $linha.rascunho.maxLanes, in: 0...20) {
                Text(String(localized: "Máximo de lanes: \(p.maxLanes == 0 ? String(localized: "global") : "\(p.maxLanes)")"))
            }
            Stepper(value: $linha.rascunho.maxTarefasPorLane, in: 0...10) {
                Text(String(localized: "Tarefas por lane: \(p.maxTarefasPorLane == 0 ? String(localized: "global") : "\(p.maxTarefasPorLane)")"))
            }
            Stepper(value: $linha.rascunho.laneTimeoutMin, in: 0...1440, step: 5) {
                Text(String(localized: "Timeout da lane (min): \(p.laneTimeoutMin == 0 ? String(localized: "global") : "\(p.laneTimeoutMin)")"))
            }
            Stepper(value: $linha.rascunho.proofTimeoutMin, in: 0...1440, step: 5) {
                Text(String(localized: "Timeout da prova (min): \(p.proofTimeoutMin == 0 ? String(localized: "global") : "\(p.proofTimeoutMin)")"))
            }
            ForEach(["baixo", "medio", "alto"], id: \.self) { esforco in
                HStack(spacing: 8) {
                    Text(String(localized: "Orçamento \(esforco) (US$)"))
                        .font(.caption).foregroundStyle(.secondary)
                    TextField(String(localized: "global"), value: orcamento(esforco),
                              format: .number.precision(.fractionLength(0...2)))
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 90)
                    Text(String(localized: "0 = global")).font(.caption2).foregroundStyle(.tertiary)
                }
            }
            TextField(String(localized: "Objetivo do projeto"), text: $linha.rascunho.planejamento.objetivo)
            TextField(String(localized: "Situação"), text: $linha.rascunho.planejamento.situacao,
                      prompt: Text(String(localized: "ex.: em dia, em risco, pausado")))
            HStack(spacing: 8) {
                TextField(String(localized: "Início (AAAA-MM-DD)"), text: $linha.rascunho.planejamento.inicio)
                TextField(String(localized: "Alvo (AAAA-MM-DD)"), text: $linha.rascunho.planejamento.alvo)
            }
            Text(String(localized: "Marcos")).font(.caption).foregroundStyle(.secondary)
            ForEach(linha.rascunho.planejamento.marcos.indices, id: \.self) { i in
                HStack(spacing: 6) {
                    TextField(String(localized: "Marco"), text: $linha.rascunho.planejamento.marcos[i].nome)
                    TextField(String(localized: "AAAA-MM-DD"), text: $linha.rascunho.planejamento.marcos[i].data)
                        .frame(width: 110)
                    Toggle(String(localized: "feito"), isOn: $linha.rascunho.planejamento.marcos[i].feito)
                        .toggleStyle(.checkbox)
                    Button {
                        linha.rascunho.planejamento.marcos.remove(at: i)
                    } label: { Image(systemName: "minus.circle") }
                        .buttonStyle(.borderless)
                }
            }
            Button {
                linha.rascunho.planejamento.marcos.append(MarcoCadastro(nome: ""))
            } label: {
                Label(String(localized: "Adicionar marco"), systemImage: "plus")
            }
            .buttonStyle(.borderless)
            TextField(String(localized: "Conferência antes do push"), text: $linha.rascunho.antesDoPush,
                      prompt: Text(String(localized: "comando; vazio = nenhuma")))
            CampoLinhas(titulo: String(localized: "Caminhos protegidos"),
                        ajuda: String(localized: "Um por linha. A lane para se mexer num deles."),
                        valores: $linha.rascunho.protegidos)
            CampoLinhas(titulo: String(localized: "Copiar para o worktree"),
                        ajuda: String(localized: "Um por linha. Arquivos fora do git que a lane precisa (ex.: AGENTS.md)."),
                        valores: $linha.rascunho.copiarParaWorktree)
        }
        acoes
    }

    /// Orçamento por esforço deste projeto; 0 remove a chave e volta a herdar o global.
    private func orcamento(_ esforco: String) -> Binding<Double> {
        Binding(
            get: { p.budgetUSD[esforco] ?? 0 },
            set: { novo in
                if novo > 0 { linha.rascunho.budgetUSD[esforco] = novo }
                else { linha.rascunho.budgetUSD.removeValue(forKey: esforco) }
            })
    }

    /// FRA-618: só libera; quem usa é o card com a etiqueta `lane:bancada`, na lane claude.
    private var campoBancada: some View {
        VStack(alignment: .leading, spacing: 3) {
            Toggle(String(localized: "Modo bancada (hardware na USB)"), isOn: $linha.rascunho.bancada)
            Text(String(localized: "Ligado, os cards com a etiqueta lane:bancada dão à lane claude só o comando bancada: listar portas USB, ler o chip, gravar um .bin do worktree e ler a serial por até 120 s. Cada uso fica registrado. Rede, Docker e shell continuam fechados."))
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    /// FRA-620: sem o check, o card não chega a In Review nem é mergeado.
    @ViewBuilder private var campoProvaRemota: some View {
        if let s = linha.salvo {
            let estadoProva = estado.provaRemota[s.projetoID]
            VStack(alignment: .leading, spacing: 3) {
                LabeledContent(String(localized: "Prova remota")) {
                    HStack(spacing: 8) {
                        Text(estadoProva?.rotulo ?? String(localized: "conferindo…"))
                            .foregroundStyle(estadoProva == .instalada ? Color.secondary : (estadoProva == nil ? .secondary : .orange))
                        if estadoProva == .falta {
                            if estado.instalandoProva == s.projetoID {
                                ProgressView().controlSize(.small)
                            } else {
                                Button(String(localized: "Instalar")) {
                                    Task { await estado.instalarProvaRemota(s.projetoID) }
                                }
                                .disabled(s.github.isEmpty || estado.instalandoProva != nil)
                                .help(String(localized: "Gera a prova no repositório do projeto e abre um PR. O merge é seu."))
                            }
                        }
                    }
                }
                if let aviso = estado.avisoProva[s.projetoID] {
                    Text(aviso).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    // MARK: Instalação (FRA-698)

    /// Como o projeto se instala. A configuração fica aqui; as ações ficam na página «Instalar».
    @ViewBuilder private var campoInstalacao: some View {
        VStack(alignment: .leading, spacing: 6) {
            LabeledContent(String(localized: "Instalação")) {
                Picker(String(localized: "Instalação"), selection: $linha.rascunho.instalacao.classe) {
                    ForEach(InstalacaoCadastro.Classe.allCases, id: \.self) { c in
                        Text(c.rotulo).tag(c)
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(maxWidth: 460)
            }
            Text(p.instalacao.classe.ajuda)
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if !p.instalacao.classeDesconhecida.isEmpty {
                Label(String(localized: "Classe desconhecida no config: \(p.instalacao.classeDesconhecida). Escolha uma acima ou corrija o arquivo."),
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.caption).foregroundStyle(.orange)
            }
            switch p.instalacao.classe {
            case .nenhuma:
                EmptyView()
            case .servico:
                campoComando(String(localized: "Subir"), $linha.rascunho.instalacao.subir,
                             ajuda: String(localized: "Programa e argumentos, sem shell. {porta} vira a porta abaixo."))
                campoComando(String(localized: "Parar"), $linha.rascunho.instalacao.parar,
                             ajuda: String(localized: "Opcional: vazio encerra o processo pelo pid. {pid} vira o pid."))
                LabeledContent(String(localized: "Porta")) {
                    TextField(String(localized: "Porta"), text: $linha.rascunho.instalacao.porta,
                              prompt: Text("8000"))
                        .labelsHidden().frame(width: 100)
                }
                campoComando(String(localized: "Saúde"), $linha.rascunho.instalacao.saude,
                             ajuda: String(localized: "URL do health check (ex.: http://127.0.0.1:{porta}/saude). Pode devolver JSON com «versao»."))
                campoComando(String(localized: "URL"), $linha.rascunho.instalacao.url,
                             ajuda: String(localized: "Endereço para abrir na tela (ex.: http://127.0.0.1:{porta}/)."))
            case .artefato:
                campoComando(String(localized: "Empacotar"), $linha.rascunho.instalacao.empacotar,
                             ajuda: String(localized: "Gera o pacote. {artefato} e {destino} são trocados abaixo."))
                campoComando(String(localized: "Validar"), $linha.rascunho.instalacao.validar,
                             ajuda: String(localized: "Opcional: roda antes de instalar; sair diferente de 0 cancela."))
                campoComando(String(localized: "Instalar"), $linha.rascunho.instalacao.instalar,
                             ajuda: String(localized: "Copia/instala no destino. Não roda em shell."))
                campoComando(String(localized: "Artefato"), $linha.rascunho.instalacao.artefato,
                             ajuda: String(localized: "Caminho do pacote produzido (ex.: ~/Developer/app/build/App.app)."))
                campoComando(String(localized: "Destino"), $linha.rascunho.instalacao.destino,
                             ajuda: String(localized: "Onde o artefato fica instalado (ex.: /Applications/App.app)."))
                Toggle(String(localized: "Instalar exige administrador"), isOn: $linha.rascunho.instalacao.requerAdmin)
                Text(String(localized: "Ligado, o vigia não instala sozinho depois do merge: a senha só é pedida quando você clica em Instalar na página Entrega."))
                    .font(.caption).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            campoComando(String(localized: "Versão"), $linha.rascunho.instalacao.versao,
                         ajuda: p.instalacao.classe == .artefato
                         ? String(localized: "Opcional: comando que imprime a versão. Sem ele, o app lê o Info.plist de um .app instalado.")
                         : String(localized: "Opcional: comando que imprime a versão em execução."))
        }
    }

    private func campoComando(_ titulo: String, _ texto: Binding<String>, ajuda: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            TextField(titulo, text: texto, prompt: Text(titulo))
                .font(.system(.callout, design: .monospaced))
            Text(ajuda).font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// PRD do norte: importar o que o repositório já tem ou criar pelo wizard.
    @ViewBuilder private var campoNorte: some View {
        if let s = linha.salvo {
            let e = estado.norte[s.projetoID]
            LabeledContent(String(localized: "Norte")) {
                HStack(spacing: 8) {
                    Text(e?.rotulo ?? String(localized: "conferindo…"))
                        .foregroundStyle(e?.ok == true || e == nil ? Color.secondary : .orange)
                        .fixedSize(horizontal: false, vertical: true)
                    switch e {
                    case .importavel?:
                        Button(String(localized: "Usar este norte")) { estado.definirNorte(s.projetoID) }
                            .help(String(localized: "Não escreve nada no repositório: o cadastro passa a apontar para \(NorteRascunho.caminhoPadrao) e nenhuma lane o edita."))
                    case .aguardandoMerge?:
                        if estado.conferindoNorte {
                            ProgressView().controlSize(.small)
                        } else {
                            Button(String(localized: "Conferir agora")) { Task { await estado.conferirNorte() } }
                                .help(String(localized: "Busca a main no GitHub e confere se o PR do norte já entrou."))
                        }
                        // O PR do norte pode ter sido fechado sem merge: refazer reabre o wizard,
                        // e o instalador reaproveita a branch e abre um PR novo.
                        Button(String(localized: "Refazer…")) { estado.wizardNorte = s }
                            .disabled(s.github.isEmpty)
                            .help(String(localized: "Se o PR do norte foi fechado ou você quer mudar o texto, refaça. Abre um PR novo (ou atualiza o aberto)."))
                    case .falta?:
                        Button(String(localized: "Criar norte…")) { estado.wizardNorte = s }
                            .disabled(s.github.isEmpty)
                            .help(s.github.isEmpty ? String(localized: "Escolha o repositório do GitHub primeiro.")
                                  : String(localized: "Rascunha o norte, você revisa e o TuttiDash abre um PR. O merge é seu."))
                    default:
                        EmptyView()
                    }
                }
            }
        }
    }

    @ViewBuilder private var campoLinear: some View {
        LabeledContent(String(localized: "Projeto no Linear")) {
            HStack(spacing: 6) {
                if estado.projetosLinear.isEmpty {
                    ListaIndisponivel(aviso: estado.avisoLinear, carregando: estado.carregandoListas) {
                        Task { await estado.carregarListas(forcar: true) }
                    }
                } else {
                    Picker(String(localized: "Projeto no Linear"), selection: Binding<String>(
                        get: { p.projetoID },
                        set: { id in if let x = estado.projetosLinear.first(where: { $0.id == id }) { estado.escolherLinear(x, linha.id) } })) {
                        if !estado.projetosLinear.contains(where: { $0.id == p.projetoID }) {
                            Text(p.projetoID.isEmpty ? String(localized: "Escolha…") : String(localized: "(fora da lista)")).tag(p.projetoID)
                        }
                        ForEach(estado.projetosLinear) { x in Text(x.rotulo).tag(x.id) }
                    }
                    .labelsHidden()
                }
                Button { Task { await estado.prepararCriacao(linha.id) } } label: {
                    Image(systemName: "plus.circle")
                }
                .buttonStyle(.borderless)
                .help(String(localized: "Criar projeto no Linear"))
                Button { Task { await estado.carregarListas(forcar: true) } } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .help(String(localized: "Atualizar a lista do Linear"))
                .disabled(estado.carregandoListas)
            }
        }
    }

    @ViewBuilder private var campoGitHub: some View {
        if estado.repos.isEmpty {
            LabeledContent(String(localized: "Repositório no GitHub")) {
                ListaIndisponivel(aviso: estado.avisoGitHub, carregando: estado.carregandoListas) {
                    Task { await estado.carregarListas(forcar: true) }
                }
            }
        } else {
            Picker(String(localized: "Repositório no GitHub"), selection: Binding<String>(
                get: { p.github }, set: { estado.escolherGitHub($0, linha.id) })) {
                if !estado.repos.contains(p.github) {
                    Text(p.github.isEmpty ? String(localized: "Escolha…") : p.github).tag(p.github)
                }
                ForEach(estado.repos, id: \.self) { r in Text(r).tag(r) }
            }
        }
    }

    @ViewBuilder private var campoPasta: some View {
        LabeledContent(String(localized: "Pasta neste Mac")) {
            HStack(spacing: 8) {
                Text(p.repo.isEmpty ? String(localized: "nenhuma") : p.repo)
                    .foregroundStyle(p.repo.isEmpty ? .secondary : .primary)
                    .lineLimit(1).truncationMode(.middle).textSelection(.enabled)
                Button(String(localized: "Escolher…")) { estado.escolherPasta(linha.id) }
            }
        }
        if !p.github.isEmpty {
            let origem = estado.origemDaPasta(p)
            if origem == p.github {
                Label(String(localized: "A pasta é um clone de \(p.github)."), systemImage: "checkmark.circle.fill")
                    .font(.caption).foregroundStyle(.green)
            } else {
                HStack {
                    Label(p.repo.isEmpty
                          ? String(localized: "Não achei um clone de \(p.github) neste Mac.")
                          : (origem == nil
                             ? String(localized: "Esta pasta não é um clone de \(p.github); as lanes não enviam nada daqui.")
                             : String(localized: "Esta pasta é de \(origem!), não de \(p.github); as lanes não enviam nada daqui.")),
                          systemImage: "exclamationmark.triangle.fill")
                        .font(.caption).foregroundStyle(.orange)
                    Spacer()
                    if let destino = RepositorioGitHub.destinoDoClone(p.github, home: estado.modelo.home) {
                        Button(estado.clonando == linha.id
                               ? String(localized: "Clonando…")
                               : String(localized: "Clonar em \(EstadoProjetos.comTil(destino, home: estado.modelo.home))")) {
                            Task { await estado.clonar(linha.id) }
                        }
                        .disabled(estado.clonando != nil)
                    }
                }
            }
        }
    }

    @ViewBuilder private var campoProva: some View {
        let sugeridas = estado.sugestoes(linha)
        LabeledContent(String(localized: "Prova")) {
            HStack(spacing: 6) {
                TextField(String(localized: "Prova"), text: $linha.rascunho.prova,
                          prompt: Text("swift test --filter {suite}"))
                    .labelsHidden()
                    .font(.system(.body, design: .monospaced))
                Menu(String(localized: "Sugestões")) {
                    if !sugeridas.isEmpty {
                        Section(String(localized: "Achadas nesta pasta")) {
                            ForEach(sugeridas, id: \.self) { s in
                                Button("\(s.titulo): \(s.comando)") { linha.rascunho.prova = s.comando }
                            }
                        }
                    }
                    Section(String(localized: "Exemplos")) {
                        ForEach(SugestaoProva.exemplos, id: \.self) { s in
                            Button("\(s.titulo): \(s.comando)") { linha.rascunho.prova = s.comando }
                        }
                    }
                }
                .fixedSize()
            }
        }
        Text(String(localized: "O comando que roda os testes quando a lane termina. {suite} é trocado pelo teste que o card pede."))
            .font(.caption).foregroundStyle(.secondary)
    }

    private var acoes: some View {
        let motivo = estado.problema(linha)
        return HStack {
            if let motivo, linha.mudou || linha.nova {
                Label(motivo, systemImage: "info.circle").font(.caption).foregroundStyle(.orange)
            }
            Spacer()
            Button(String(localized: "Cancelar")) {
                if let aoCancelar { aoCancelar() } else { estado.cancelar(linha.id) }
            }
            Button(linha.nova ? String(localized: "Adicionar") : String(localized: "Salvar")) {
                estado.salvar(linha.id)
                aoSalvar?()
            }
            .buttonStyle(.borderedProminent)
            .disabled(motivo != nil || !linha.mudou)
        }
    }
}

/// Cria o projeto no Linear e já o escolhe no cadastro. O time é obrigatório no
/// Linear; o resto (repositório, pasta) continua sendo escolhido aqui.
private struct CriarProjetoSheet: View {
    @ObservedObject var estado: EstadoProjetos
    let linhaID: UUID
    /// Time do projeto que a linha já aponta, quando há um: evita trocar de time sem querer.
    let timeSugerido: String
    @Environment(\.dismiss) private var fechar
    @State private var nome = ""
    @State private var timeID = ""
    @State private var erro: String?
    @State private var criando = false

    private var podeCriar: Bool {
        !criando && !nome.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !timeID.isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(String(localized: "Criar projeto no Linear")).font(.title3.weight(.semibold))
            Text(String(localized: "O projeto nasce no Linear, no time escolhido. Depois escolha o repositório do GitHub e a pasta aqui no cadastro."))
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            TextField(String(localized: "Nome do projeto"), text: $nome,
                      prompt: Text(String(localized: "Como aparece no Linear")))
                .textFieldStyle(.roundedBorder)
            if estado.carregandoTimes {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text(String(localized: "Carregando os times…")).foregroundStyle(.secondary)
                }
            } else if estado.times.isEmpty {
                HStack(spacing: 6) {
                    Label(estado.avisoTimes ?? String(localized: "Nenhum time no seu Linear."),
                          systemImage: "exclamationmark.triangle.fill")
                        .font(.caption).foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(String(localized: "Tentar de novo")) { Task { await estado.carregarTimes() } }
                }
            } else {
                Picker(String(localized: "Time do projeto"), selection: $timeID) {
                    Text(String(localized: "Escolha…")).tag("")
                    ForEach(estado.times) { t in Text(t.nome).tag(t.id) }
                }
            }
            if let e = erro {
                Label(e, systemImage: "exclamationmark.triangle.fill").font(.caption).foregroundStyle(.red)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Spacer()
                Button(String(localized: "Cancelar")) { fechar() }
                    .keyboardShortcut(.cancelAction)
                Button(criando ? String(localized: "Criando…") : String(localized: "Criar no Linear")) {
                    Task {
                        criando = true
                        erro = await estado.criarProjeto(nome: nome, timeID: timeID, linhaID: linhaID)
                        criando = false
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(!podeCriar)
            }
        }
        .padding(20)
        .frame(width: 460)
        .task {
            await estado.carregarTimes()
            sugerirTime()
        }
        // A lista de times chega depois da folha abrir: o time sugerido entra quando ela chega.
        .onChange(of: estado.times) { _, _ in sugerirTime() }
    }

    /// Um time só já vem escolhido; com vários, vale o time do projeto que a linha aponta.
    private func sugerirTime() {
        guard timeID.isEmpty else { return }
        if !timeSugerido.isEmpty, estado.times.contains(where: { $0.id == timeSugerido }) {
            timeID = timeSugerido
        } else if estado.times.count == 1 {
            timeID = estado.times[0].id
        }
    }
}

/// Lista que ainda não chegou (carregando) ou não pôde ser lida (aviso + tentar de novo).
private struct ListaIndisponivel: View {
    let aviso: String?
    let carregando: Bool
    let tentar: () -> Void
    var body: some View {
        HStack(spacing: 6) {
            if carregando {
                ProgressView().controlSize(.small)
                Text(String(localized: "Carregando…")).foregroundStyle(.secondary)
            } else {
                Text(aviso ?? String(localized: "Lista indisponível.")).font(.caption).foregroundStyle(.orange)
                    .multilineTextAlignment(.trailing).textSelection(.enabled)
                Button(String(localized: "Tentar de novo"), action: tentar)
            }
        }
    }
}

private struct Selo: View {
    let texto: String
    let cor: Color
    var body: some View {
        Text(texto).font(.caption2.weight(.semibold))
            .padding(.horizontal, 6).padding(.vertical, 1)
            .background(cor.opacity(0.18), in: Capsule())
            .foregroundStyle(cor)
    }
}

/// Lista de texto, um item por linha. O texto cru fica no `@State` enquanto se digita (senão a
/// linha vazia do Enter some na hora) e vira a lista a cada mudança.
private struct CampoLinhas: View {
    let titulo: String
    let ajuda: String
    @Binding var valores: [String]
    @State private var texto = ""

    private static func lista(_ t: String) -> [String] {
        t.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(titulo)
            TextEditor(text: $texto)
                .font(.system(.callout, design: .monospaced))
                .frame(minHeight: 54)
                .scrollContentBackground(.hidden)
                .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 6))
            Text(ajuda).font(.caption).foregroundStyle(.secondary)
        }
        .onAppear { texto = valores.joined(separator: "\n") }
        .onChange(of: texto) { _, novo in
            let l = Self.lista(novo)
            if l != valores { valores = l }
        }
        .onChange(of: valores) { _, novos in
            if Self.lista(texto) != novos { texto = novos.joined(separator: "\n") }
        }
    }
}


/// Identificador do popup de projeto (novo ou edição).
struct PopupProjeto: Identifiable {
    let id: UUID
}

/// Popup de cadastro (novo ou edição): reusa o mesmo formulário da linha, sem abrir a lista.
struct EditorProjetoPopup: View {
    @Binding var linha: LinhaCadastro
    @ObservedObject var estado: EstadoProjetos
    var titulo = String(localized: "Novo projeto")
    var subtitulo = String(localized: "Escolha o projeto do Linear, o repositório do GitHub e a pasta deste Mac.")
    var fechar: () -> Void
    var cancelar: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Image(systemName: "square.grid.2x2")
                    .font(.system(size: 20, weight: .medium))
                    .foregroundStyle(.tint)
                    .frame(width: 36, height: 36)
                    .background(.quaternary, in: RoundedRectangle(cornerRadius: 9))
                VStack(alignment: .leading, spacing: 2) {
                    Text(titulo).font(.title3.weight(.semibold))
                    Text(subtitulo)
                        .font(.callout).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                Button { fechar() } label: {
                    Image(systemName: "xmark.circle.fill").font(.title3)
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .help(String(localized: "Fechar"))
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
            Divider()
            Form {
                LinhaProjeto(linha: $linha, estado: estado,
                             aoSalvar: fechar, aoCancelar: cancelar,
                             mostrarCabecalho: false)
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
        }
        .frame(minWidth: 760, minHeight: 680)
        .onChange(of: linha.salvo != nil) { _, salvo in
            if salvo { fechar() }
        }
        .onChange(of: linha.aberto) { _, aberto in
            if !aberto { fechar() }
        }
    }
}
