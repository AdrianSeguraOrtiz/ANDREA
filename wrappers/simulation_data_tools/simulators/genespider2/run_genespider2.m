function run_genespider2(request_path, output_dir)
% Execute the public GeneSPIDER2 MATLAB API for the ANDREA wrapper.
%
% Python owns ANDREA validation and normalization. This MATLAB entrypoint
% intentionally only calls GeneSPIDER2 functions and writes raw matrices.

if nargin < 2
    error('run_genespider2 requires request_path and output_dir.');
end

raw = fileread(request_path);
request = jsondecode(raw);

if ~exist(output_dir, 'dir')
    mkdir(output_dir);
end

genespider_home = getenv('GENESPIDER2_HOME');
if isempty(genespider_home)
    genespider_home = '/opt/genespider';
end
if ~isdeployed
    addpath(genpath(genespider_home));
end

rng(double(request.seed), 'twister');
if isfield(request, 'threads')
    try
        maxNumCompThreads(double(request.threads));
    catch ME
        warning('ANDREA:GeneSPIDER2:Threads', 'maxNumCompThreads failed: %s', ME.message);
    end
end

A = resolve_network(request);
writematrix(A, fullfile(output_dir, 'network_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');

mode = char(request.mode);
switch mode
    case 'bulk_perturbational'
        P = readmatrix(char(request.perturbation_matrix_path), 'FileType', 'text', 'Delimiter', '\t');
        Net = datastruct.Network(A, 'andrea_bulk_perturbational');
        X = Net.G * P;
        [E, stdE] = datastruct.noise( ...
            X, P, ...
            'SNR', double(request.bulk_snr), ...
            'SNR_model', string(request.bulk_snr_model));
        Y = X + E;
        writematrix(P, fullfile(output_dir, 'perturbation_design_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(X, fullfile(output_dir, 'bulk_noise_free_response.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(E, fullfile(output_dir, 'bulk_noise_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(stdE, fullfile(output_dir, 'bulk_noise_std.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(Y, fullfile(output_dir, 'expression_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        save(fullfile(output_dir, 'bulk_perturbational_raw.mat'), 'A', 'P', 'X', 'E', 'stdE', 'Y');

    case 'bulk_time_series'
        selected_gene = double(request.perturbed_gene_index);
        if selected_gene == 0
            outgoing = A ~= 0;
            outgoing(1:size(A, 1) + 1:end) = false;
            [degree, selected_gene] = max(sum(outgoing, 1));
            if degree == 0
                error('ANDREA:GeneSPIDER2:NoRegulators', ...
                    'Automatic perturbation selection requires a gene with an outgoing regulatory edge.');
            end
        end
        p = zeros(size(A, 1), 1);
        p(selected_gene) = double(request.perturbation_strength);
        [L, timestep] = simulate_time_series( ...
            A, p, double(request.time_points), double(request.input_noise_std));
        time_values = (0:double(request.time_points)) * timestep;
        time_file = fopen(fullfile(output_dir, 'time_grid.tsv'), 'w');
        if time_file < 0
            error('Cannot open the native time grid for writing.');
        end
        time_cleanup = onCleanup(@() fclose(time_file));
        fprintf(time_file, 'column\ttimepoint\n');
        fprintf(time_file, 'timepoint_%03d\t%.17g\n', [0:double(request.time_points); time_values]);
        clear time_cleanup;
        writematrix(p, fullfile(output_dir, 'time_series_perturbation_vector.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(L, fullfile(output_dir, 'expression_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        save(fullfile(output_dir, 'bulk_time_series_raw.mat'), 'A', 'p', 'L', 'timestep', 'time_values', 'selected_gene');

    case 'single_cell_perturbational'
        P = readmatrix(char(request.perturbation_matrix_path), 'FileType', 'text', 'Delimiter', '\t');
        [Y, X, Ed, Eg, SCC] = datastruct.scdata( ...
            A, P, ...
            'SNR', double(request.single_cell_snr), ...
            'SNRc', double(request.single_cell_control_snr), ...
            'SNR_model', string(request.single_cell_snr_model), ...
            'raw_counts', logical(request.single_cell_raw_counts), ...
            'right_tail', double(request.single_cell_right_tail), ...
            'negbin_prob', double(request.single_cell_negbin_prob), ...
            'disper', double(request.single_cell_dispersion), ...
            'n_clusts', double(request.single_cell_n_clusts), ...
            'logbase', double(request.single_cell_logbase), ...
            'ds_min', double(request.single_cell_ds_min), ...
            'ds_max', double(request.single_cell_ds_max));
        writematrix(P, fullfile(output_dir, 'perturbation_design_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(Y, fullfile(output_dir, 'expression_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(X, fullfile(output_dir, 'single_cell_noise_free_fold_change.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(Ed, fullfile(output_dir, 'single_cell_dropout_mask.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(Eg, fullfile(output_dir, 'single_cell_gaussian_noise.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        writematrix(SCC, fullfile(output_dir, 'single_cell_control_counts.tsv'), 'FileType', 'text', 'Delimiter', '\t');
        save(fullfile(output_dir, 'single_cell_perturbational_raw.mat'), 'A', 'P', 'Y', 'X', 'Ed', 'Eg', 'SCC');

    otherwise
        error('Unsupported GeneSPIDER2 mode: %s', mode);
end

session_info = fopen(fullfile(output_dir, 'matlab_session_info.txt'), 'w');
fprintf(session_info, 'matlab_version=%s\n', version);
fprintf(session_info, 'genespider_home=%s\n', genespider_home);
fprintf(session_info, 'mode=%s\n', mode);
if strcmp(mode, 'bulk_time_series')
    fprintf(session_info, 'time_integrator=forward_euler\n');
    fprintf(session_info, 'time_step=%.17g\n', timestep);
    fprintf(session_info, 'perturbed_gene_index=%d\n', selected_gene);
end
fclose(session_info);
end

function [L, timestep] = simulate_time_series(A, p, time_points, input_noise_std)
% Preserve the pinned simts linear dynamics and noise draws. Its original
% 0.1*min(abs(eig(A))) freezes singular networks; use a positive rate-scaled
% step instead. This does not stabilize or otherwise change the network A.
rate_scale = norm(A, inf);
if ~isfinite(rate_scale)
    error('ANDREA:GeneSPIDER2:InvalidRates', 'Network rates must be finite.');
end
timestep = 0.1 / max(rate_scale, 1);
if ~isfinite(timestep) || timestep <= 0
    error('ANDREA:GeneSPIDER2:InvalidTimeStep', 'Network rates do not permit a finite positive time step.');
end
x = zeros(size(A, 1), 1);
L = zeros(size(A, 1), time_points + 1);
for t = 1:time_points
    dx = A * x + p + input_noise_std .* randn(size(p));
    x = x + dx * timestep;
    if any(~isfinite(x))
        error('ANDREA:GeneSPIDER2:NonfiniteTrajectory', ...
            'The requested linear dynamics overflowed; reduce the network rates or simulation length.');
    end
    L(:, t + 1) = x;
end
end

function A = resolve_network(request)
network_source = char(request.network_source);
switch network_source
    case 'input_tsv'
        A = readmatrix(char(request.input_network_matrix_path), 'FileType', 'text', 'Delimiter', '\t');
    case 'scalefree2'
        A = datastruct.scalefree2( ...
            double(request.num_genes), ...
            double(request.average_degree), ...
            'alpha', double(request.scalefree2_alpha), ...
            'pasign', double(request.activation_probability));
    otherwise
        error('Unsupported network_source: %s', network_source);
end
end
