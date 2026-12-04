function gps_capture_analyze(requestFile)
% Analyze stored GPS L1 C/A receiver samples and publish one numeric chart set.
request = bds_capture_read_json(requestFile);
fs = request.sampleRateHz;
file = fopen(request.source, 'r', request.byteOrder);
assert(file >= 0, 'Unable to open receiver samples.');
cleanup = onCleanup(@() fclose(file));
fftSize = 4096;
window = 0.5 - 0.5*cos(2*pi*(0:fftSize-1)'/fftSize);
spectrum = zeros(fftSize,1);
probeSize = fs/50;
probe = complex(zeros(probeSize,1));
sampleCount = 0;
windows = 0;
while true
    raw = fread(file, [2 fftSize], 'int16=>double');
    count = size(raw,2);
    if count == 0, break; end
    iq = complex(raw(1,:),raw(2,:)).'/32768;
    take = min(count, probeSize-sampleCount);
    if take > 0
        probe(sampleCount+(1:take)) = iq(1:take);
    end
    sampleCount = sampleCount+count;
    if count < fftSize
        if count == 1
            taper = 1;
        else
            taper = 0.54 - 0.46*cos(2*pi*(0:count-1)'/(count-1));
        end
    else
        taper = window;
    end
    spectrum = spectrum + abs(fft(iq.*taper,fftSize)).^2/(fs*sum(taper.^2));
    windows = windows+1;
end
assert(windows > 0, 'No receiver samples in volume.');
charts.spectrum = struct('kind','spectrum','powerUnit','dBFS/Hz', ...
    'frequencyMHz',(-fftSize/2:fftSize/2-1)*fs/fftSize/1e6, ...
    'powerDbWPerHz',10*log10(max(fftshift(spectrum/windows),realmin)));
charts.search = [];
charts.correlation = [];
if sampleCount >= probeSize
    [charts.search, charts.correlation] = acquire_ca(probe, fs);
end
bds_capture_json(request.result,charts);
end

function [search, correlation] = acquire_ca(probe, fs)
% Accumulate independent millisecond correlations to tolerate navigation-bit flips.
samplesPerMs = fs/1000;
factor = find(mod(samplesPerMs,1:max(1,floor(fs/5e6))) == 0,1,'last');
iq = mean(reshape(probe,factor,[]),1).';
samplesPerMs = samplesPerMs/factor;
fs = fs/factor;
frequencies = (-5000:500:5000).';
taps = [2 6;3 7;4 8;5 9;1 9;2 10;1 8;2 9;3 10;2 3; ...
    3 4;5 6;6 7;7 8;8 9;9 10;1 4;2 5;3 6;4 7; ...
    5 8;6 9;1 3;4 6;5 7;6 8;7 9;8 10;1 6;2 7;3 8;4 9];
chipIndex = floor((0:samplesPerMs-1)'*1023/samplesPerMs)+1;
codes = zeros(samplesPerMs,size(taps,1));
for prn = 1:size(taps,1)
    chips = ca_code(taps(prn,:));
    codes(:,prn) = chips(chipIndex);
end
replica = conj(fft(codes,[],1));
seconds = (0:numel(iq)-1)'/fs;
peakScore = -Inf;
bestPrn = 1;
bestMap = [];
% Exclude DC from the receiver samples before carrier removal.
iq = iq-mean(iq);
transformed = cell(numel(frequencies),1);
for f = 1:numel(frequencies)
    wiped = iq.*exp(-2i*pi*frequencies(f)*seconds);
    transformed{f} = fft(reshape(wiped,samplesPerMs,[]),[],1);
end
for prn = 1:size(taps,1)
    scores = zeros(numel(frequencies),samplesPerMs);
    for f = 1:numel(frequencies)
        values = ifft(transformed{f}.*replica(:,prn),[],1);
        power = mean(abs(values).^2,2);
        scores(f,:) = power.'/max(mean(power),realmin);
    end
    score = max(scores,[],'all');
    if score > peakScore
        peakScore = score;
        bestMap = scores;
        bestPrn = prn;
    end
end
[~,index] = max(bestMap(:));
[row,column] = ind2sub(size(bestMap),index);
delay = (0:samplesPerMs-1)*1023/samplesPerMs;
binCount = min(512,samplesPerMs);
edges = round(linspace(0,samplesPerMs,binCount+1));
pooled = zeros(numel(frequencies),binCount);
centers = zeros(1,binCount);
for bin = 1:binCount
    indices = edges(bin)+1:edges(bin+1);
    pooled(:,bin) = max(bestMap(:,indices),[],2);
    centers(bin) = mean(delay(indices));
end
search = struct('kind','search','prn',bestPrn,'codeLengthChips',1023, ...
    'delayChips',centers,'frequencyKHz',frequencies/1000, ...
    'scoreDb',10*log10(max(pooled,realmin)), ...
    'peakDelayChips',delay(column),'peakFrequencyKHz',frequencies(row)/1000);
offsets = -round(5*samplesPerMs/1023):round(5*samplesPerMs/1023);
correlation = struct('kind','correlation','prn',bestPrn,'dopplerHz',frequencies(row), ...
    'offsetChips',offsets*1023/samplesPerMs,'peakScore',peakScore, ...
    'power',bestMap(row,mod(column-1+offsets,samplesPerMs)+1));
end

function chips = ca_code(taps)
g1 = true(1,10);
g2 = true(1,10);
chips = zeros(1023,1);
for index = 1:numel(chips)
    chips(index) = 1-2*xor(g1(10),xor(g2(taps(1)),g2(taps(2))));
    g1 = [xor(g1(3),g1(10)) g1(1:9)];
    g2 = [mod(sum(g2([2 3 6 8 9 10])),2) ~= 0 g2(1:9)];
end
end
