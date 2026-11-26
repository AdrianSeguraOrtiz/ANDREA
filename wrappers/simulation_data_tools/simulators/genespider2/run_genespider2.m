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
if ~isnumeric(A) || ~isreal(A) || ~isequal(size(A), [double(request.num_genes), double(request.num_genes)]) || any(~isfinite(A), 'all')
    error('ANDREA:GeneSPIDER2:InvalidNetwork', 'The native network must be a finite, real square matrix matching num_genes.');
end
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
        timestep = export_time_series(A, request, output_dir);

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
if session_info < 0
    error('Cannot open the MATLAB session information for writing.');
end
session_cleanup = onCleanup(@() fclose(session_info));
fprintf(session_info, 'native_api_version=2\n');
fprintf(session_info, 'matlab_version=%s\n', version);
fprintf(session_info, 'genespider_home=%s\n', genespider_home);
fprintf(session_info, 'mode=%s\n', mode);
if strcmp(mode, 'bulk_time_series')
    fprintf(session_info, 'time_series_function=datastruct.simts\n');
    fprintf(session_info, 'time_integrator=forward_euler\n');
    fprintf(session_info, 'time_step=%.17g\n', timestep);
end
clear session_cleanup;
end

function timestep = export_time_series(A, request, output_dir)
% Organize independent calls to the unchanged upstream simulator. Its native
% step is calculated here only to validate and label the returned states.
n = size(A, 1);
time_points = double(request.time_points);
replicates_per_condition = double(request.replicates_per_condition);
if ~isscalar(time_points) || ~isfinite(time_points) || time_points < 1 || time_points ~= fix(time_points)
    error('ANDREA:GeneSPIDER2:InvalidTimePoints', 'time_points must be a positive integer.');
end
if ~isscalar(replicates_per_condition) || ~isfinite(replicates_per_condition) || replicates_per_condition < 1 || replicates_per_condition ~= fix(replicates_per_condition)
    error('ANDREA:GeneSPIDER2:InvalidReplicates', 'replicates_per_condition must be a positive integer.');
end

selected_gene = 0;
if isempty(request.input_vectors)
    selected_gene = double(request.perturbed_gene_index);
    if ~isscalar(selected_gene) || ~isfinite(selected_gene) || selected_gene < 0 || selected_gene > n || selected_gene ~= fix(selected_gene)
        error('ANDREA:GeneSPIDER2:InvalidPerturbation', 'perturbed_gene_index must be an integer between zero and num_genes.');
    end
    if selected_gene == 0
        outgoing = A ~= 0;
        outgoing(1:n + 1:end) = false;
        [degree, selected_gene] = max(sum(outgoing, 1));
        if degree == 0
            error('ANDREA:GeneSPIDER2:NoRegulators', ...
                'Automatic perturbation selection requires a gene with an outgoing regulatory edge.');
        end
    end
    input_vectors = zeros(n, 1);
    input_vectors(selected_gene) = double(request.perturbation_strength);
else
    % The request has one row per condition and one column per expression gene.
    requested_vectors = double(request.input_vectors);
    if isvector(requested_vectors) && numel(requested_vectors) == n
        input_vectors = requested_vectors(:);
    else
        input_vectors = requested_vectors';
    end
end
if ~isreal(input_vectors) || size(input_vectors, 1) ~= n || any(~isfinite(input_vectors), 'all')
    error('ANDREA:GeneSPIDER2:InvalidPerturbation', 'Each input vector must contain one finite, real value per gene.');
end

if isempty(request.input_noise_by_gene)
    stdp = double(request.input_noise_std);
else
    stdp = double(request.input_noise_by_gene(:));
end
if ~isreal(stdp) || ~(isscalar(stdp) || isequal(size(stdp), [n, 1])) || any(~isfinite(stdp), 'all') || any(stdp < 0, 'all')
    error('ANDREA:GeneSPIDER2:InvalidNoise', 'Input noise must be a finite nonnegative scalar or one value per gene.');
end

if isempty(request.observation_steps)
    observation_steps = 0:time_points;
else
    observation_steps = double(request.observation_steps(:)');
end
if numel(observation_steps) < 2 || any(~isfinite(observation_steps)) || any(observation_steps ~= fix(observation_steps)) || any(observation_steps < 0) || any(observation_steps > time_points) || any(diff(observation_steps) <= 0)
    error('ANDREA:GeneSPIDER2:InvalidObservationSteps', 'observation_steps must contain at least two strictly increasing integer steps between zero and time_points.');
end

timestep = 0.1 * min(abs(eig(A)));
if ~isfinite(timestep) || timestep <= 0
    error('ANDREA:GeneSPIDER2:InvalidTimeStep', 'The original datastruct.simts time step is not finite and positive for this network. The wrapper does not modify the native integrator.');
end
time_values = (0:time_points) * timestep;
if any(~isfinite(time_values)) || any(diff(time_values) <= 0)
    error('ANDREA:GeneSPIDER2:InvalidTimeGrid', 'The original simulator does not provide a finite, increasing time grid for this request.');
end

condition_count = size(input_vectors, 2);
trajectory_count = condition_count * replicates_per_condition;
observations_per_trajectory = numel(observation_steps);
native_trajectories = zeros(n, time_points + 1, trajectory_count);
expression = zeros(n, observations_per_trajectory * trajectory_count);
trajectory_seeds = zeros(1, trajectory_count);
condition_indices = zeros(1, trajectory_count);
replicate_indices = zeros(1, trajectory_count);
time_file = fopen(fullfile(output_dir, 'time_grid.tsv'), 'w');
if time_file < 0
    error('Cannot open the native time grid for writing.');
end
time_cleanup = onCleanup(@() fclose(time_file));
fprintf(time_file, 'column\ttimepoint\tcondition\treplicate\tseries_id\tstep\n');
trajectory_index = 0;
for condition_index = 1:condition_count
    p = input_vectors(:, condition_index);
    for replicate_index = 1:replicates_per_condition
        trajectory_index = trajectory_index + 1;
        trajectory_seed = mod(double(request.seed) + trajectory_index, 2^32);
        rng(trajectory_seed, 'twister');
        L = datastruct.simts(A, p, time_points, stdp, false);
        if ~isequal(size(L), [n, time_points + 1]) || ~isreal(L) || any(~isfinite(L), 'all')
            error('ANDREA:GeneSPIDER2:InvalidNativeTrajectory', ...
                'datastruct.simts returned a nonfinite or incorrectly sized trajectory for condition %d, replicate %d.', condition_index, replicate_index);
        end
        native_trajectories(:, :, trajectory_index) = L;
        output_indices = (trajectory_index - 1) * observations_per_trajectory + (1:observations_per_trajectory);
        expression(:, output_indices) = L(:, observation_steps + 1);
        trajectory_seeds(trajectory_index) = trajectory_seed;
        condition_indices(trajectory_index) = condition_index;
        replicate_indices(trajectory_index) = replicate_index;
        for step = observation_steps
            fprintf(time_file, 'c%03d_r%03d_t%03d\t%.17g\tcondition_c%03d\tr%03d\tc%03d_r%03d\t%d\n', ...
                condition_index, replicate_index, step, time_values(step + 1), ...
                condition_index, replicate_index, condition_index, replicate_index, step);
        end
    end
end
clear time_cleanup;
writematrix(input_vectors, fullfile(output_dir, 'time_series_perturbation_vectors.tsv'), 'FileType', 'text', 'Delimiter', '\t');
writematrix(expression, fullfile(output_dir, 'expression_matrix.tsv'), 'FileType', 'text', 'Delimiter', '\t');
save(fullfile(output_dir, 'bulk_time_series_raw.mat'), 'A', 'input_vectors', 'stdp', ...
    'native_trajectories', 'expression', 'timestep', 'time_values', 'observation_steps', ...
    'trajectory_seeds', 'condition_indices', 'replicate_indices', 'selected_gene');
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
    case 'scalefree'
        A = datastruct.scalefree(double(request.num_genes), double(request.average_degree));
    otherwise
        error('Unsupported network_source: %s', network_source);
end
end
