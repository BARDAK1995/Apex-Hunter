/** The shape of the car, a Tesla Model 3 of 2024 in its true size. One smooth skin goes over a net of lines, as a body designer draws them. The bonnet and the glass are two smooth sheets inside of it. The panels of the car are cut out of these three. */
import { AXLES, CAR, PART, Pile, Skin, TRACK, between, on, rowAt, sheet, steps } from "./solid.js";
import { smooth } from "./light.js";

// The ribs of the skin, from the middle of the nose around the right side to the middle of the tail. A rib is a line over the car from its lower edge up to the bonnet or the glass. A point is [ahead, up, right, crease] in centimetres, and a crease near 1 is a sharp edge. The points of one row lie on one line around the car.
// Row 0 is the lower edge, 2 the lip, 4 the crease over the sill, 6 the edge of the rear bumper, 7 the gap under the boot, 8 the shoulder and the edge of the nose, 11 the lip of the boot, 12 the lower and 13 the upper edge of the side windows, and 15 the edge of the bonnet and of the glass. Row 16 lies inside of it and only gives the slope there.
const RIBS = [
  [[195, 15.7, 0], [225.3, 19.9, 0], [237.5, 23.3, 0, 0.62], [226.6, 28.7, 0], [237.2, 35, 0, 0.57], [235.3, 40.6, 0], [237.2, 50.6, 0], [237.5, 52.8, 0], [238, 58, 0, 0.47], [236.3, 59.9, 0], [235.6, 60.5, 0], [235.1, 60.9, 0], [233.8, 61.8, 0], [232.1, 63, 0], [231.6, 63.4, 0], [229.5, 64.7, 0], [217.5, 70.3, 0]],
  [[195, 15.7, 20], [224.2, 20, 20], [236.3, 23.4, 20, 0.62], [226.4, 28.7, 20.2], [236.2, 34.8, 19.9, 0.63], [234.5, 41.6, 20], [236.1, 50.5, 20], [236.5, 53.7, 20], [236.8, 58.2, 20, 0.46], [235.7, 59.3, 19.6], [234.5, 60.3, 19.1], [233.6, 61, 18.7], [232.6, 61.8, 18.3], [231.1, 62.9, 17.8], [229.9, 63.7, 17.3], [228.7, 64.5, 16.9], [216.8, 70.2, 15.5]],
  [[194, 15.7, 40], [220.8, 19.8, 40], [232.1, 23.5, 40, 0.62], [225.6, 28.6, 40.2], [232.7, 35.1, 40.2, 0.95], [230.6, 41.3, 40], [232.1, 51, 40], [232.5, 54, 40], [232.6, 58.6, 40, 0.49], [231.3, 60, 40.2], [230.1, 61, 40.2], [228.9, 61.9, 39.9], [228.2, 62.5, 39.5], [227.3, 63.2, 38.4], [226.3, 64.1, 36.3], [225.5, 64.6, 33.9], [214.4, 70.5, 29.2]],
  [[192, 15.8, 54], [216.2, 19.6, 55], [226.4, 23.6, 55.2, 0.85], [224.4, 28.4, 55.2], [226.5, 36.4, 54.8, 0.52], [225, 42.6, 54.9], [226, 50.4, 54.9], [226.4, 54.4, 54.9], [226.6, 59.1, 54.9, 0.42], [222.3, 63.3, 54.6], [219.9, 65.5, 54.4], [216.5, 67.8, 53.2], [215.9, 68.2, 52.4], [215.6, 68.8, 49.2], [216.7, 68.3, 45.1], [217.8, 67.8, 43.2], [210.3, 72, 33.8]],
  [[198, 16.2, 66], [210.4, 19.1, 68], [217.7, 23.9, 68, 0.85], [216.9, 28.2, 67.5], [218.1, 39.6, 68, 0.28], [217.1, 44.7, 68.2], [217.5, 51.4, 68.3], [217.8, 55.9, 68.3], [217.8, 60.2, 68.1, 0.35], [213.5, 65.1, 68.5], [211.2, 67.6, 68.2], [206.9, 71.1, 67], [205, 72.3, 64.7], [203.9, 73.5, 58.3], [205.2, 73.4, 52.9], [207, 72.7, 48.5], [202.1, 75.3, 37.5]],
  [[197, 15.7, 77], [202, 18.8, 78.1], [207.4, 23.9, 78.4, 0.85], [207.1, 28.2, 78.2], [207.9, 42.1, 78.9, 0.04], [207.6, 46.6, 78.9], [207.6, 53.3, 79.2], [207.3, 57.6, 79.3], [206.5, 61.5, 79.1, 0.62], [200.8, 65.7, 80.2], [197.9, 69.7, 79], [196.2, 73.2, 76.8], [195.7, 74.4, 75.5], [192.5, 77.9, 64.9], [193.3, 78, 58.9], [195, 77.6, 53.5], [190.7, 79.4, 42.3]],
  [[194, 15.4, 82], [194.4, 20.5, 85.2], [193.9, 26.5, 86.7, 0.52], [194.1, 33.2, 87.7], [194.2, 40.8, 88.6, 0.31], [194.3, 48.6, 88.6], [194.3, 53.9, 88.2], [194.4, 58.7, 87.3], [194.2, 63, 86], [191.9, 68.7, 83.3], [190.6, 71.6, 82], [188.3, 75.9, 78.9], [187.4, 77.7, 77], [184.8, 81, 63.4], [183.2, 81.7, 61], [181, 82.2, 58.5], [177.3, 83.4, 47]],
  [[172.8, 16.6, 81], [172.4, 23.6, 85.8], [172, 31.5, 88.2], [172.1, 43.2, 89.6], [172.1, 46, 90], [172.1, 52, 90.8], [172, 57.1, 91.4], [172, 64.6, 91.7], [172.1, 69.7, 91.3], [172.1, 73.4, 89.7], [171.9, 77.1, 86.2], [172, 80.6, 81.9], [172.1, 83.3, 78.1], [170, 85.6, 66.4], [168.7, 85.7, 64.2], [167.5, 85.6, 62.5], [164.4, 86.4, 50.9]],
  [[150.3, 16.8, 79.8], [150.4, 23, 84.2], [150.2, 30, 87], [150, 35.8, 89], [149.9, 46.7, 90.6], [149.9, 50.9, 91.1], [150, 54.3, 91.6], [150, 63.1, 92.1], [150, 71.5, 92], [150, 76.8, 91.2], [150, 79.9, 88.1], [150, 83.3, 83.7], [150, 86.2, 79.6], [150, 89.3, 70.1], [150, 89.1, 68.4], [150, 88.8, 66.7], [147.5, 89.5, 55]],
  [[128.1, 16.1, 79], [128, 21.8, 83.4], [128, 28.8, 86.8], [128, 37.7, 89.2], [127.9, 43.2, 90], [127.9, 50.6, 90.5], [128, 59.7, 91.7], [128, 64.5, 92], [128, 73.3, 90.9], [128, 78.1, 88.8], [128, 81.6, 86.7], [128, 85, 84.2], [128, 88.5, 80.7], [129.6, 91.7, 72.7], [130.4, 91.5, 71.7], [131.5, 91, 70.1], [131.5, 91.5, 58.1]],
  [[107.4, 15.2, 78.5], [107.3, 19.8, 82.8], [107.1, 26.8, 86.4], [107.1, 34.6, 88.5], [107.1, 40.9, 89.5], [107, 49, 90.5], [107, 57, 90.7], [107, 66.3, 90.1], [107, 74, 89.1, 0.34], [106.9, 80.3, 86.9], [106.1, 83.3, 85.5], [105.1, 86.7, 83.2], [105.3, 90, 80.1], [108.9, 92.7, 75.4], [110.8, 92.4, 73.8], [112, 92.5, 72.9], [112, 93.4, 60.9]],
  [[92, 15.1, 77.4], [92, 18.3, 81.4], [91.9, 24.7, 85.4], [91.9, 31.8, 87.2], [91.9, 39, 88.3, 0.24], [91.9, 45, 88.8], [92, 54.6, 89.3], [92, 65, 89.5], [92, 74.6, 89, 0.95], [92, 79.3, 87.1], [92, 83.2, 85.4], [91.9, 86.5, 83.4], [91.9, 89.5, 80.7, 0.71], [93.1, 94.5, 77.8, 0.14], [95, 96.2, 75.5], [96.8, 97.4, 72.5], [96.8, 100.2, 60.5]],
  [[60, 15.1, 74.6], [60, 17.9, 79.8], [60, 24.2, 84.1], [60, 33.1, 87, 0.08], [60, 38.1, 88.6, 0.62], [60, 44.3, 88.4], [60, 52.6, 89.1], [60, 63, 89.8], [60, 76.6, 89.8, 0.9], [60, 80.3, 87.9], [60, 84.3, 86], [60, 88.4, 83.7], [60, 92.2, 81.2, 0.93], [60, 114.7, 72.9, 0.63], [60.1, 116.4, 70.8], [60.1, 117.5, 68], [61.5, 119.6, 56.1]],
  [[20, 15.2, 75.1], [20, 18.4, 80.6], [20, 24.2, 84.5], [20, 33.1, 87.4, 0.21], [20, 39.5, 90, 0.59], [20, 46.6, 88.3], [20, 52.6, 88.7], [20, 62.6, 89.7], [20, 78.6, 90.5, 0.75], [20, 82.2, 88.6], [20, 86.1, 86.5], [20, 90.2, 84.2], [20, 94, 82, 0.43], [20, 129.5, 69, 0.91], [20.2, 131.5, 66], [20.4, 132.6, 63.4], [21.6, 133.8, 51.4]],
  [[-20, 15, 75.4], [-20, 18.4, 79.7], [-20, 23.6, 83.4], [-20, 32.6, 86.6, 0.41], [-20, 41.4, 90.2, 0.68], [-20, 49.9, 89.2], [-20, 57.4, 89.8], [-20, 65.5, 90.7], [-20, 80, 90.9, 0.39], [-20, 84.4, 88.6], [-20, 88.3, 86.4], [-20, 91.7, 84.2], [-20, 95.6, 81.9, 0.74], [-20, 136, 65.2, 0.91], [-20, 137.8, 62.7], [-19.9, 139.1, 60.3], [-19.2, 140.2, 48.3]],
  [[-60, 15.1, 75.4], [-60, 18.6, 80.8], [-60.1, 23.4, 84.4], [-60, 32.9, 87.5, 0.6], [-60, 43.8, 90.6, 0.73], [-60, 51.6, 90], [-60, 56.8, 90.2], [-60, 68, 91], [-60, 81, 89.8, 0.7], [-60, 85.5, 87.6], [-60, 89.5, 85.4], [-60, 93.6, 82.7], [-60, 98, 79.9, 0.81], [-60, 136.2, 62.8, 0.86], [-60, 138.2, 60.7], [-60, 139.8, 58.3], [-59.4, 141.2, 46.3]],
  [[-92, 15.2, 76.4], [-92, 18.7, 81.6], [-92, 23.7, 84.9], [-92, 32.5, 87.9], [-92, 48.4, 90.6, 0.2], [-92, 52.2, 90.7], [-92, 59.7, 91], [-92, 69.9, 90.6], [-92, 82.5, 88.9, 0.44], [-92, 86.8, 87.3], [-92, 90.8, 85.6], [-92, 93.8, 83.4], [-92, 100.7, 76.8, 0.64], [-92, 132.9, 61.8, 0.75], [-92, 135.3, 59.4], [-92, 137.1, 56.7], [-91.4, 138.9, 44.7]],
  [[-115, 15.9, 77.4], [-115, 20.4, 82.6], [-115, 26, 86], [-115, 36.3, 89.2], [-115.1, 50.8, 91], [-115, 54.8, 91.4], [-115, 59.6, 91.9], [-115, 70.2, 92.2], [-115, 81.6, 89.2, 0.1], [-115, 86.7, 87.5], [-115, 91.3, 85.9], [-115, 95.1, 82.8], [-115, 101.8, 73.8, 0.13], [-115, 128.3, 61.5, 0.65], [-115.1, 131.1, 58.8], [-115, 133.2, 55.5], [-114.3, 135.2, 43.5]],
  [[-137, 16.9, 78], [-137, 21.4, 83], [-137, 27, 86.3], [-136.9, 38.7, 90.2], [-136.9, 49.4, 91.8], [-136.8, 53, 92.1], [-136.9, 59.7, 92.4], [-137, 73.6, 92.4], [-137, 80.8, 90.5], [-137, 86.5, 87.9], [-137, 91.2, 85.7], [-137, 96.6, 83.2, 0.71], [-137, 100.5, 73.8, 0.19], [-137, 122.6, 60.9, 0.67], [-137.2, 125.7, 57.8], [-137.1, 128, 54.1], [-136.3, 130.1, 42.1]],
  [[-158, 17.6, 77.6], [-158, 21.6, 82.8], [-158, 27, 86.3], [-157.9, 37.1, 89.8], [-158.2, 47.7, 91.4], [-158.3, 50.6, 91.6], [-158, 60.1, 91.8], [-158, 70.8, 91.9], [-158, 80.8, 88.3], [-158, 86.5, 85.9], [-158, 91.6, 83.8], [-158, 96.5, 81.7, 0.42], [-158, 101.4, 70.2], [-157.9, 115.2, 61, 0.27], [-158.3, 119.1, 56.8], [-158.1, 121.8, 52.5], [-156.1, 124.3, 40.6]],
  [[-180.2, 17.7, 76.5], [-180.1, 21, 82.3], [-179.8, 26.7, 85.9], [-179.7, 33.4, 88], [-179.9, 44.6, 89.7], [-180, 49.8, 89.6], [-180.1, 53.6, 89.3], [-178.9, 66, 87.1], [-179.2, 79.8, 84.3], [-179.4, 85.7, 82.9], [-179.6, 91.3, 80.9], [-180.1, 96.9, 78.2, 0.38], [-183, 101.1, 67.2], [-183, 108.7, 57.6], [-182.5, 112.6, 52.5], [-180.9, 114.8, 46.9], [-177, 118, 35.6]],
  [[-185, 17.8, 75.6], [-187, 21.6, 78.8], [-187.2, 27.3, 83.1], [-187.4, 32.8, 85.2], [-187.5, 44, 86.4], [-187.6, 50.6, 86.4], [-187.6, 54.5, 86, 0.45], [-186.4, 66.1, 84.6], [-186.5, 81.4, 82.5, 0.13], [-186.5, 86.2, 81.4], [-186.3, 91.3, 79.7], [-186.1, 96.6, 76.9, 0.36], [-188.2, 100.5, 67.1], [-187.8, 106.8, 57.6], [-187.6, 111.4, 50.7], [-185.6, 113.8, 42.8], [-176.9, 118.1, 34.5]],
  [[-189.5, 17.6, 73], [-193.5, 23, 75.8], [-194.9, 28.4, 79.4], [-195.3, 32.8, 81.1], [-195.8, 43.5, 82.6], [-195.9, 50.8, 82.8], [-195.9, 55.9, 82.6, 0.95], [-194.6, 65.7, 81.8], [-194, 82.6, 80.4, 0.12], [-193.7, 87.2, 79.7], [-193.2, 91.6, 78.4], [-192.4, 96.1, 76.2, 0.52], [-193.1, 99.8, 67.1], [-192.2, 105.4, 57.6], [-192, 110.6, 47.9], [-189.5, 113.1, 38], [-178.8, 117.7, 32.5]],
  [[-193, 17.7, 67], [-203.8, 24, 69.3], [-206.4, 29.3, 71.8], [-207.7, 33.6, 73.1], [-210, 43.2, 74.4], [-210.8, 50.1, 75], [-211.1, 56.3, 75.1, 0.95], [-208.6, 64.3, 74.5], [-205.7, 83.4, 74.8], [-205.2, 87.4, 74.8], [-204.3, 91.6, 74.3], [-202, 96.7, 72.6, 0.71], [-202.1, 99, 65.1], [-199.7, 104.7, 54.8], [-198.3, 109.7, 40.8], [-193.5, 112.9, 27.6], [-182.2, 117.5, 23.8]],
  [[-195, 17.8, 60.4], [-206.2, 20.6, 63.3], [-213.8, 26.2, 65, 0.3], [-215.3, 34, 65], [-217.6, 43, 64.8], [-219, 49.6, 64.8], [-219.4, 57.4, 64.9, 0.95], [-215.3, 63.8, 64.8, 0.6], [-211.6, 85.9, 65.2, 0.8], [-211.9, 87.7, 64.3, 0.9], [-209.7, 92, 64.6], [-205.7, 98.3, 63.7, 0.48], [-205, 101.1, 59], [-202, 106.2, 49.1], [-200.6, 109.8, 34.1], [-195.5, 112.8, 20], [-183.7, 117.4, 17.6]],
  [[-195.5, 17.8, 50], [-210.6, 21.9, 50], [-223.6, 27, 50, 0.6], [-223.3, 34.6, 50], [-224.6, 43.3, 50], [-225.7, 50.9, 50], [-225.8, 57.6, 49.9, 0.33], [-221.3, 64.9, 50, 0.9], [-217.7, 85.9, 50, 0.95], [-218.6, 87.8, 49.6, 0.95], [-216, 93.1, 49.3], [-215.6, 102.4, 50.4, 0.95], [-213.1, 103.9, 46.2], [-208.5, 106.4, 38.4], [-203.8, 110, 24.3], [-196.5, 112.8, 12.9], [-184.5, 117.4, 11.7]],
  [[-195.5, 17.8, 26], [-213.7, 23.5, 26], [-231.3, 28.5, 26, 0.66], [-230, 35, 26], [-230.6, 44.3, 26], [-231.7, 51.7, 26], [-231.9, 59, 26, 0.83], [-226.7, 65, 26, 0.95], [-221.5, 85.7, 26, 0.95], [-227, 87.6, 26.1, 0.95], [-223.8, 95.6, 26], [-226.3, 104.3, 26.3, 0.52], [-222, 105.4, 24], [-215.6, 107, 20.1], [-206.6, 110, 12.5], [-196.9, 112.9, 6.5], [-184.9, 117.5, 5.8]],
  [[-195.5, 17.8, 0], [-214.5, 23.6, 0], [-233.1, 30.2, 0, 0.7], [-231.6, 35.5, 0], [-232.7, 44.7, 0], [-233.7, 51.9, 0], [-234, 58.2, 0, 0.39], [-227.6, 65.1, 0, 0.95], [-221.6, 85.7, 0, 0.95], [-228.3, 87.5, 0, 0.92], [-225.4, 95.9, 0], [-228, 105.3, 0, 0.48], [-225.7, 105.6, 0], [-216.4, 107.2, 0], [-205.1, 110.1, 0], [-197.2, 112.8, 0], [-185.2, 117.4, 0]],
];
// The bonnet and the glass from the windscreen to the boot, as heights over the plan of the car in metres.
const bonnet = sheet([0, 0.2, 0.4, 0.6, 0.75], [
  [1, 0.9838, 0.978, 0.9639, 0.9456, 0.931],
  [1.25, 0.9409, 0.9388, 0.9321, 0.9218, 0.9129],
  [1.5, 0.8962, 0.8957, 0.8936, 0.8896, 0.8859],
  [1.72, 0.85, 0.849, 0.8476, 0.8462, 0.8449],
  [1.9, 0.8008, 0.7994, 0.7965, 0.793, 0.7902],
  [2.04, 0.7542, 0.7515, 0.7445, 0.7356, 0.7287],
  [2.15, 0.7128, 0.7073, 0.6945, 0.6785, 0.6662],
  [2.24, 0.6739, 0.6662, 0.648, 0.6245, 0.6057],
  [2.33, 0.6298, 0.6213, 0.5985, 0.5665, 0.5396],
]);
const glass = sheet([0, 0.24, 0.46, 0.62, 0.75], [
  [-2, 1.1171, 1.108, 1.0809, 1.0492, 1.018],
  [-1.75, 1.2119, 1.2, 1.1708, 1.1417, 1.1156],
  [-1.5, 1.2952, 1.283, 1.2544, 1.2269, 1.2027],
  [-1.2, 1.3713, 1.3609, 1.3359, 1.3101, 1.2855],
  [-0.9, 1.4182, 1.41, 1.3888, 1.3655, 1.343],
  [-0.6, 1.4387, 1.4312, 1.4123, 1.3931, 1.3761],
  [-0.3, 1.4364, 1.4286, 1.4107, 1.395, 1.383],
  [0, 1.4084, 1.4009, 1.3837, 1.3677, 1.3543],
  [0.3, 1.3455, 1.3398, 1.3228, 1.3015, 1.2787],
  [0.6, 1.2417, 1.2374, 1.2185, 1.1899, 1.1574],
  [0.9, 1.102, 1.0954, 1.0722, 1.0411, 1.0085],
  [1.3, 0.8834, 0.8684, 0.8381, 0.8143, 0.7965],
]);
const [BELT, TOP, EDGE] = [12, 13, 15];
const skin = new Skin(RIBS.map((rib) => rib.map(([ahead, up, right, crease = 0]) => [ahead / 100, up / 100, right / 100, 0.1 * crease / (1 - crease)])));
const foot = skin.way[10]; // The foot of the windscreen, where the bonnet meets the glass.
const [ARCH, LIP] = [0.394, 0.447]; // The radius of a wheel arch, and where its lip begins.
const WELL = 0.24; // How far down the walls behind the wheels go.
const BENT = 0.28; // How much the normals of a side window turn from its lower to its upper edge, so that the light runs over it as over a bent pane.

/** The right mirror as sections from the door outwards, in centimetres. A line is [right, front, back, lower edge of the paint, top, underside]. The foot under it has the same form without a shell. */
const MIRROR = [
  [85.2, 78, 65.2, 94.5, 94.6, 94.4], [86, 78.4, 64.9, 94.5, 99.9, 91], [87.2, 78.3, 64.4, 94.6, 103.5, 91.1], [89, 77.3, 63.6, 94.7, 105, 91.3], [95, 73.5, 60.9, 94.9, 104.3, 92],
  [99, 70.7, 59.1, 95.1, 103.5, 92.6], [101.7, 68.3, 57.9, 95.3, 101.4, 93], [103.5, 65.6, 57.1, 95.4, 98.2, 93.9], [104.4, 61.5, 56.9, 95.4, 95.5, 95.3],
];
const FOOT = [[78, 95, 71, 93.7, 93.7, 90], [80.4, 87, 71.6, 93.7, 93.7, 90.3], [83, 82, 72.2, 94.1, 94.1, 90.7], [86.5, 79.5, 71, 94.4, 94.4, 91.2]];
// The way around a section, as parts of its depth and of its height over the paint or under it. The pieces are the dark underside, the painted shell and the glass.
const ROUND = [
  [[0, 0], [0.02, -0.5], [0.15, -0.95], [0.5, -1], [0.85, -0.75], [1, -0.3], [1, 0]],
  [[1, 0], [0.93, 0.35], [0.8, 0.68], [0.62, 0.9], [0.42, 1], [0.22, 0.98], [0.08, 0.85]],
  [[0.08, 0.85], [0, 0]],
];

const minus = (a, b) => a.map((v, k) => v - b[k]);
const cross = (u, v) => [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
/** The share of the sky that a side of the car sees. Low down the road and the car itself hide it. */
const open = (up) => between(0.42, 1, smooth(0.12, 0.6, up));
/** A point of the skin with its normal. `more` is a way across the car in metres that is added to the row. At an edge `side` takes the panel over it (1) or under it (-1). */
function spot(s, row, more = 0, side = 0) {
  const e = 0.002, [a, b] = [Math.max(0, s - e), Math.min(skin.length, s + e)].map((at) => on(skin.across(at), row, more)), here = skin.across(s);
  const [c, d] = [on(here, row, more - (side > 0 ? 0 : e)), on(here, row, more + (side < 0 ? 0 : e))];
  return { p: on(here, row, more), n: cross(minus(d, c), minus(b, a)) };
}
/** A point of a sheet with its normal. */
function lying(height, ahead, right) {
  const e = 0.004, slope = (dx, dz) => (height(ahead + dx, right + dz) - height(ahead - dx, right - dz)) / 2 / e;
  return { p: [ahead, height(ahead, right), right], n: [-slope(e, 0), 1, -slope(0, e)] };
}

// How finely the car is cut. The last one is for the PC, the middle one for the phone, and the first one for cars that are far away or in the mirror of the road. `round` is half the width of a crease in metres. `top` goes from the edge of the bonnet or the glass to the middle of the car.
const LEVELS = [
  { nose: 5, arch: 5, doors: 5, tail: 6, round: 0, side: [0, 2, 6, 8, 11, BELT], window: [BELT, TOP], rail: [TOP, EDGE], top: [0, 0.45, 1] },
  { nose: 14, arch: 13, doors: 14, tail: 17, round: 0.01, side: [0, 1, 2, 3, 3.5, 4, 5, 6, 7, 8, 9, 10, 11, BELT], window: [BELT, 12.5, TOP], rail: [TOP, 14, EDGE], top: [0, 0.07, 0.3, 0.6, 1] },
  { nose: 22, arch: 18, doors: 20, tail: 26, round: 0.008, side: [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.4, 4.8, 5.4, 6, 6.5, 7, 7.5, 8, 8.5, 9, 9.5, 10, 10.5, 11, 11.5, BELT], window: [BELT, 12.33, 12.67, TOP], rail: [TOP, 13.5, 14, 14.5, EDGE], top: [0, 0.05, 0.15, 0.32, 0.55, 0.78, 1] },
];
const CREASES = [2, 4, 6, 7, 8, 9, 11]; // The rows that are sharp somewhere. They get three rows of points, so that the light runs over a small round edge.

/** The place on the way around the car at which its side has a point. */
function besides(ahead, up) {
  let i = 6;
  while (i < RIBS.length - 6 && RIBS[i + 1][8][0] > ahead * 100) i++;
  let s = skin.way[i];
  for (let k = 0; k < 6; k++) s += on(skin.across(s), rowAt(skin.across(s), up))[0] - ahead;
  return s;
}
/** The columns of points from the nose to the tail. Over a wheel a column begins at the lip of the arch. */
function columnsOf({ nose, arch, doors, tail }) {
  const over = (axle) => steps(0, Math.PI, arch).map((a) => { const up = CAR.wheel + LIP * Math.sin(a), s = besides(axle + LIP * Math.cos(a), up); return { s, from: rowAt(skin.across(s), up), axle, a }; });
  const [front, rear] = AXLES.map(over), plain = (from, to, n) => steps(from, to, n).map((s) => ({ s }));
  const ahead = Math.max(1, Math.round(doors * (foot - front.at(-1).s) / (rear[0].s - front.at(-1).s)));
  return [...plain(0, front[0].s, nose), ...front, ...plain(front.at(-1).s, foot, ahead), ...plain(foot, rear[0].s, doors - ahead).slice(1), ...rear, ...plain(rear.at(-1).s, skin.length, tail)];
}

/** The painted shell with its windows, and the dark parts under it. */
export function carBody(quality) {
  const level = LEVELS[quality], pile = new Pile(), columns = columnsOf(level);
  for (const side of [1, -1]) {
    const flip = ([x, y, z]) => [x, y, z * side];
    const put = ({ p, n }, tag) => pile.point(flip(p), flip(n), tag);
    const dark = (p, n, sky) => pile.point(flip(p), flip(n), [PART.plain, 0, 0, sky]);
    /** One panel of the skin between two rows. The tag of a point holds its way in metres from both edges of the panel. */
    const panel = (rows, part) => pile.grid(columns.map((c) => {
      const curve = skin.across(c.s), [low, high] = [rows[0], rows.at(-1)];
      const wayTo = (row, more) => { const j = Math.min(curve.t.length - 2, Math.floor(row)); return between(curve.t[j], curve.t[j + 1], row - j) + more; };
      return rows.flatMap((row) => (level.round && CREASES.includes(row) ? [[row, -level.round], [row, 0], [row, level.round]] : [[row, 0]])).map(([row, more]) => {
        if (c.from !== undefined && wayTo(row, more) < wayTo(c.from, 0)) [row, more] = [c.from, 0];
        const found = spot(c.s, row, more, row === low ? 1 : row === high ? -1 : 0), under = wayTo(row, more) - wayTo(low, 0), over = wayTo(high, 0) - wayTo(row, more);
        if (part === PART.window) {
          const [a, b] = [on(curve, BELT), on(curve, TOP)], l = Math.hypot(...found.n), up = minus(b, a);
          found.n = found.n.map((v, k) => v / l + BENT * up[k] * (under - over) / (under + over));
        }
        return put(found, [part, under, over, open(found.p[1])]);
      });
    }));
    panel(level.side, PART.body);
    panel(level.window, PART.window);
    panel(level.rail, PART.rail);

    /** One half of a sheet inside of the skin. Its lines go from the edge to the middle of the car, where `middle` tells their place. The tag holds the way in metres from the edge. */
    const cover = (columns, height, middle, part) => pile.grid(columns.map(({ s }) => {
      const [edge, a, b] = [s, Math.max(0, s - 0.01), Math.min(skin.length, s + 0.01)].map((at) => on(skin.across(at), EDGE)), run = Math.hypot(b[0] - a[0], b[2] - a[2]);
      return level.top.map((f) => {
        const right = edge[2] * (1 - f), ahead = between(edge[0], middle(edge[0]), 1 - (1 - f) ** 2), found = lying(height, ahead, right);
        if (!f) found.p = edge;
        return put(found, [part, Math.abs((ahead - edge[0]) * (b[2] - a[2]) - (right - edge[2]) * (b[0] - a[0])) / run, 0, 1]);
      });
    }));
    cover(columns.filter((c) => c.s <= foot), bonnet, (x) => 1.315 + 0.5 * (x - 1.12), PART.bonnet);
    cover(columns.filter((c) => c.s >= foot), glass, (x) => x + 0.195 * smooth(0.2, 1.12, x) + 0.32 * smooth(-1, -1.97, x), PART.roof);
    pile.grid([bonnet, glass].map((height) => level.top.map((f) => { const [x, , z] = on(skin.across(foot), EDGE); const [ahead, right] = [between(x, 1.315, 1 - (1 - f) ** 2), z * (1 - f)]; return dark([ahead, height(ahead, right), right], [-1, 0, 0], 0.3); })));

    // The lips of the wheel arches and the dark walls behind them.
    for (const axle of AXLES) {
      const strips = Array.from({ length: 7 }, () => []), over = columns.filter((c) => c.axle === axle);
      const leg = (c) => level.side.filter((row) => row < c.from).map((row) => ({ ...c, from: row })); // A lip goes down to the lower edge of the body.
      for (const { s, a, from } of [...leg(over[0]), ...over, ...leg(over.at(-1)).reverse()]) {
        const { p, n } = spot(s, from), [c, d] = [Math.cos(a), Math.sin(a)], l = Math.hypot(...n), out = n.map((v) => v / l), inward = [-c, -d, 0];
        const turn = 0.65 * d * (out[0] * c + out[1] * d), plane = [out[0] - turn * c, out[1] - turn * d, out[2]]; // The lip follows the body, but over the wheel it is almost upright.
        const rim = [axle + ARCH * c, p[1] - (LIP - ARCH) * d, p[2] + (plane[0] * c + plane[1] * d) / out[2] * (LIP - ARCH)], back = [rim[0], Math.max(rim[1], WELL), 0.52];
        const lip = (p, n, share) => put({ p, n }, [PART.body, 0, 0, share * open(p[1])]);
        strips[0].push(lip(p, plane, 1));
        strips[1].push(lip(rim, plane, 0.9));
        strips[2].push(lip([rim[0] - c * 0.006, rim[1] - d * 0.006, rim[2] - 0.01], inward, 0.3));
        strips[3].push(dark(rim, inward, 0.25));
        strips[4].push(dark(back, inward, 0.1));
        strips[5].push(dark(back, [0, 0, 1], 0.1));
        strips[6].push(dark([rim[0], WELL, 0.52], [0, 0, 1], 0.1));
      }
      pile.grid(strips.slice(0, quality ? 3 : 2));
      pile.grid(strips.slice(3, 5));
      pile.grid(strips.slice(5));
    }

    // The mirror and its foot.
    const some = (list) => (quality ? list : list.filter((_, i) => i % 3 === 0 || i === list.length - 1)); // A far car has a simpler mirror.
    const loft = (sections, way, tag) => {
      const rows = sections.map(([right, front, back, low, top, under]) => way.map(([a, b]) => [between(back, front, a) / 100, (low + (b > 0 ? b * (top - low) : b * (low - under))) / 100, right / 100]));
      const beside = (list, i) => minus(list[Math.min(i + 1, list.length - 1)], list[Math.max(i - 1, 0)]);
      pile.grid(rows.map((row, i) => row.map((p, k) => pile.point(flip(p), flip(cross(beside(row, k), beside(rows.map((r) => r[k]), i))), tag))));
    };
    ROUND.forEach((way, i) => loft(some(MIRROR), some(way), [i === 1 ? PART.paint : PART.plain, 0, 0, 0.9]));
    for (let i = 0; i < 4; i++) loft(some(FOOT), [[0, 0], [0, -1], [1, -1], [1, 0], [0, 0]].slice(i, i + 2), [PART.plain, 0, 0, 0.6]);
  }
  // The floor closes the car from below.
  pile.grid([1, -1].map((side) => columns.map((c) => { const [x, y, z] = on(skin.across(c.s), 0); return pile.point(c.axle ? [x, WELL, 0.52 * side] : [x, y, z * side], [0, -1, 0], [PART.plain, 0, 0, 0.1]); })));
  if (!quality) for (const axle of AXLES) for (const side of [1, -1]) disc(pile, axle, side, 2 * level.arch);
  return pile.geometry();
}

/** A flat wheel for a car that is far away. It has twice the corners of the wheel arch, so that the thin edge of the rim stays whole. */
function disc(pile, axle, side, n) {
  const ring = (r, z, out, up, part, shade) => steps(0, Math.PI * 2, n).map((a) => pile.point([axle - Math.cos(a) * r, CAR.wheel + Math.sin(a) * r, z * side], [-Math.cos(a) * up, Math.sin(a) * up, out * side], [part, Math.cos(a) * r, Math.sin(a) * r, shade]));
  const [r, z] = [CAR.wheel, TRACK + 0.112];
  pile.grid([ring(r, z - 0.22, 0, 1, PART.tyre, 0.5), ring(r, z, 0, 1, PART.tyre, 0.5)]);
  pile.grid([ring(r, z, 1, 0.6, PART.tyre, 0.7), ring(0.2425, z, 1, -0.1, PART.tyre, 0.7)]);
  pile.grid([ring(0.2425, z, 1, 0.25, PART.rim, 0.8), ring(0, z - 0.02, 1, 0, PART.rim, 0.8)]);
}
