function gps_capture_attach(stateDirectory)
%GPS_CAPTURE_ATTACH Use this already signed-in desktop for receiver analysis.
% Run once after opening MATLAB. The timer follows service restarts.
stateDirectory = char(stateDirectory);
assert(isfolder(stateDirectory),'Start the Python service first and check its output directory.');
tag = ['Re2030 GPS analysis: ' stateDirectory];
existing = timerfindall('Tag',tag);
if ~isempty(existing)
    stop(existing);
    delete(existing);
end
listener = timer('Tag',tag,'ExecutionMode','fixedSpacing','Period',1, ...
    'TimerFcn',@(~,~) poll(stateDirectory));
start(listener);
fprintf('Re2030 desktop analysis connected to %s\n',stateDirectory);
end

function poll(stateDirectory)
sessionFile = fullfile(stateDirectory,'desktop-session.json');
if ~isfile(sessionFile), return; end
try
    session = bds_capture_read_json(sessionFile);
    id = session.worker_id;
    if ~ischar(id) || isempty(regexp(id,'^[0-9a-f]{32}$','once')), return; end
    directory = fullfile(stateDirectory,'workers',id);
    lease = dir(fullfile(directory,'LEASE'));
    if isempty(lease) || (now-lease.datenum)*86400>30 || isfile(fullfile(directory,'SHUTDOWN'))
        return;
    end
    marker = fullfile(directory,'ready.json');
    bds_capture_json(marker,struct('ready',true));
    commandFile = fullfile(directory,'command.json');
    if ~isfile(commandFile), return; end
    % Rename to claim the request before opening it.
    claimedFile = fullfile(directory,'accepted.json');
    [claimed,~] = movefile(commandFile,claimedFile,'f');
    if ~claimed, return; end
    command = bds_capture_read_json(claimedFile);
    delete(claimedFile);
    if ~ischar(command.id) || isempty(regexp(command.id,'^[0-9a-f]{32}$','once'))
        return;
    end
    code = 0;
    try
        assert(strcmp(command.entry,'gps_capture_analyze'),'Unsupported desktop analysis request.');
        gps_capture_analyze(command.requestFile);
    catch err
        code = 1;
        append_error(command.logFile,err);
    end
    bds_capture_json(marker,struct('ready',true));
    bds_capture_json(fullfile(directory,[command.id '.json']),struct('exitCode',code));
catch err
    fprintf(2,'Re2030 analysis connection: %s\n',err.message);
end
end

function append_error(path,err)
report = getReport(err,'extended','hyperlinks','off');
fprintf(2,'%s\n',report);
file = fopen(path,'at','n','UTF-8');
if file >= 0
    cleanup = onCleanup(@() fclose(file));
    fprintf(file,'%s\n',report);
end
end
